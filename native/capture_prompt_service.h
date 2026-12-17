#pragma once

// File Info capture-prompt end-to-end service preparation: native_jobs
// schema additions, persisted prompt settings, and the pipe-thread ->
// UI-thread posting protocol for the capture File Info dialog. Header-only
// and pure: no window creation, no SQLite, no network and no registry here.
// ui_dialogs::show_file_info_dialog is invoked by main.cpp on the UI thread
// through the callbacks/platform glue described below; this header only owns
// the queue between the producing (pipe) thread and that UI thread and the
// persisted-field/settings models the eventual wiring needs.
//
// Python behaviours mirrored (live code wins):
//  * App.show_file_info (app/main.py:2884-2936): with show_file_info on, the
//    FileInfoDialog (app/main.py:332-515) returns start/later/cancel; start
//    resumes only that job, later persists it paused, cancel drops it, and
//    "remember" stores config["category_paths"][category] = dest_dir
//    (app/main.py:2934-2936). With the setting off the same /file-info path
//    bypasses the dialog and auto-starts (app/main.py:2885-2892).
//  * Settings defaults (app/config_store.py:31-42, app/main.py:132-137 and
//    app/ipc.py:195-196,213): show_file_info=true, show_queue_panel=false,
//    remember_category=true. category_paths has no DEFAULTS entry; it is
//    created on first remember (app/main.py:2935) and read only when
//    remember_category is on (FileInfoDialog._folder, app/main.py:423-426).
//  * IPC (/file-info, app/ipc.py:321-341): the callback has only accepted
//    the request for display; Python persisted after user approval. The
//    native protocol below is stricter (persist-before-ack): the host ack
//    must never block on a human, so a paused placeholder row is committed
//    BEFORE the prompt is posted and BEFORE the ack returns its task id.
//    If the UI never answers, the placeholder simply stays paused; it is
//    never auto-started and never silently deleted.
//
// Persist-before-ack contract (main.cpp integration, not done here):
//  1. Pipe thread: decide_capture_prompt says prompt_required. Insert the
//     placeholder native_jobs row with status 'paused' (plus the new
//     description/source_url/category and created_at=now columns) and COMMIT.
//     Only a committed row may be acked or posted.
//  2. Post the PromptRequest to the thread-safe queue below and notify the
//     UI thread (proposed WM_CAPTURE_PROMPT = WM_APP + 26; offsets in use in
//     main.cpp today are +1 WM_UPDATED, +2 WM_TRAY, +20/+21 grabber and
//     +25 WM_LINK_PROBED, so +26 is the next free slot after +25).
//  3. Ack immediately with the persisted placeholder id. Never wait for the
//     dialog on the pipe thread.
//  4. UI thread: drain_one(), optionally read the probe slot, show
//     ui_dialogs::show_file_info_dialog, then complete() (or abandon() on
//     timeout/shutdown) and apply_prompt_outcome() with Store callbacks:
//     start -> UPDATE fields + status='queued' then notify the scheduler,
//     later -> UPDATE edited fields keeping status='paused',
//     cancel -> DELETE the placeholder row, abandon -> touch nothing.
//     remember_category_path persists the category_paths setting afterwards
//     (mirroring app/main.py:2934-2936, after the job is persisted).
//
// Existing rows and the new columns: description/source_url keep '' and
// category keeps 'General' via ALTER defaults (core/state.py:30,36-37 use
// the same defaults for downloads). created_at is INTEGER epoch seconds in
// native rows; rows that predate the column have no recoverable creation
// time, so the backfill is deliberately 0 = unknown (rowid is not a clock),
// which the duplicate dialog renders as "(unknown)".

#include "queue_persistence.h"
#include "ui_parity.h"

#include <algorithm>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace capture_prompt_service {

// ---------------------------------------------------------------------------
// Schema migration definitions (queue_persistence::ColumnMigration style)
// ---------------------------------------------------------------------------

// Same struct type queue_persistence uses, so the Store-ctor probe/alter
// loop in main.cpp can iterate both lists unchanged.
using ColumnMigration = queue_persistence::ColumnMigration;

inline const std::vector<ColumnMigration>& column_migrations() {
    static const std::vector<ColumnMigration> migrations = {
        {"native_jobs", "description",
         "ALTER TABLE native_jobs ADD COLUMN description TEXT NOT NULL DEFAULT ''",
         "SELECT description FROM native_jobs LIMIT 0"},
        {"native_jobs", "source_url",
         "ALTER TABLE native_jobs ADD COLUMN source_url TEXT NOT NULL DEFAULT ''",
         "SELECT source_url FROM native_jobs LIMIT 0"},
        {"native_jobs", "category",
         "ALTER TABLE native_jobs ADD COLUMN category TEXT NOT NULL DEFAULT 'General'",
         "SELECT category FROM native_jobs LIMIT 0"},
        // Epoch seconds. Default 0 = unknown for pre-existing rows: their
        // rowid order says nothing about wall-clock creation time, and
        // inventing a timestamp would corrupt date sorting/display.
        {"native_jobs", "created_at",
         "ALTER TABLE native_jobs ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0",
         "SELECT created_at FROM native_jobs LIMIT 0"},
    };
    return migrations;
}

// Deliberately empty: the ALTER defaults above ARE the backfill for legacy
// rows ('' / 'General' / 0). No UPDATE may invent a created_at for them.
inline const std::vector<const char*>& backfill_statements() {
    static const std::vector<const char*> statements = {};
    return statements;
}

inline std::vector<std::string> backfill_notes() {
    return {
        "description: existing rows keep '' (ALTER DEFAULT); no backfill needed",
        "source_url: existing rows keep '' (ALTER DEFAULT); no source was recorded",
        "category: existing rows keep 'General' (ALTER DEFAULT, core/state.py:37)",
        "created_at: existing rows keep 0 meaning unknown; rowid is not a "
        "clock, so no timestamp is invented; dialogs show \"(unknown)\"",
    };
}

inline constexpr std::int64_t kUnknownCreatedAt = 0;
inline bool created_at_known(std::int64_t created_at) {
    return created_at > kUnknownCreatedAt;
}
inline const char* unknown_created_at_display() { return "(unknown)"; }
// Caller formats a known epoch however it likes; unknown stays "(unknown)".
inline std::string date_display_for_created_at(std::int64_t created_at,
                                               const std::string& formatted) {
    return created_at_known(created_at) ? formatted
                                         : unknown_created_at_display();
}

// The four persisted fields a prompt outcome may store on a native_jobs row.
// Strings are the UTF-8 forms the pure models use; main.cpp binds them to
// its wide Row fields. category is never empty after sanitizing.
struct JobInfoFields {
    std::string description;
    std::string source_url;
    std::string category = "General";
    std::int64_t created_at = kUnknownCreatedAt;  // 0 = unknown (legacy rows)
};

inline JobInfoFields sanitize_job_info_fields(JobInfoFields fields) {
    fields.description = ui_parity::clip_utf8(
        ui_parity::strip_controls(fields.description), 2000);
    fields.source_url =
        ui_parity::clip_utf8(ui_parity::strip_controls(fields.source_url), 8192);
    fields.category = ui_parity::trim(fields.category);
    if (fields.category.empty()) fields.category = "General";
    fields.category = ui_parity::clip_utf8(
        ui_parity::strip_controls(fields.category), 200);
    if (fields.created_at < 0) fields.created_at = kUnknownCreatedAt;
    return fields;
}

inline JobInfoFields job_info_from_acceptance(
        const ui_parity::CaptureAcceptance& acceptance,
        std::int64_t created_at = kUnknownCreatedAt) {
    JobInfoFields fields;
    fields.description = acceptance.description;
    fields.source_url = acceptance.source_url_to_store;
    fields.category = acceptance.category;
    fields.created_at = created_at;
    return sanitize_job_info_fields(std::move(fields));
}

// ---------------------------------------------------------------------------
// Persisted prompt settings (native_settings keys)
// ---------------------------------------------------------------------------

inline constexpr const char* kShowFileInfoKey = "show_file_info";
inline constexpr const char* kShowQueuePanelKey = "show_queue_panel";
inline constexpr const char* kRememberCategoryKey = "remember_category";
inline constexpr const char* kCategoryPathsKey = "category_paths";

// Python defaults: config_store.py:31,33,42 / main.py:132-133,137.
inline bool default_show_file_info() { return true; }
inline bool default_show_queue_panel() { return false; }
inline bool default_remember_category() { return true; }

struct CapturePromptSettingsModel {
    bool show_file_info = default_show_file_info();
    bool show_queue_panel = default_show_queue_panel();
    bool remember_category = default_remember_category();
    // category -> folder, as written by "Remember this path for ..." and
    // read by FileInfoDialog._folder (app/main.py:423-426, 2935). Keys are
    // case-preserved category names; folders are absolute destination dirs
    // (Python keeps them only when os.path.isdir, a caller-side check).
    std::map<std::string, std::string> category_paths;
};

enum class SettingsIssueCode {
    none,
    invalid_bool,                   // warning; Python default substituted
    invalid_category_paths_json,    // error; whole value treated as {}
    category_paths_not_object,      // error; whole value treated as {}
    category_path_entry_dropped,    // warning; one entry skipped
};
inline const char* settings_issue_name(SettingsIssueCode code) {
    switch (code) {
        case SettingsIssueCode::none: return "none";
        case SettingsIssueCode::invalid_bool: return "invalid_bool";
        case SettingsIssueCode::invalid_category_paths_json:
            return "invalid_category_paths_json";
        case SettingsIssueCode::category_paths_not_object:
            return "category_paths_not_object";
        case SettingsIssueCode::category_path_entry_dropped:
            return "category_path_entry_dropped";
    }
    return "none";
}
struct SettingsIssue {
    std::string field;
    SettingsIssueCode code = SettingsIssueCode::none;
    bool is_error = false;
    std::string message;
};
inline bool has_settings_issue(const std::vector<SettingsIssue>& issues,
                               SettingsIssueCode code) {
    for (const SettingsIssue& issue : issues)
        if (issue.code == code) return true;
    return false;
}

inline std::string encode_bool_setting(bool value) { return value ? "1" : "0"; }

// Accepts the "1"/"0" form encode writes plus JSON-ish spellings a
// hand-edited native_settings row might carry. Anything else warns and
// falls back, mirroring config_store bool(...) coercion to the default.
inline bool decode_bool_setting(const std::string& text, bool fallback,
                                const std::string& field,
                                std::vector<SettingsIssue>* issues = nullptr) {
    std::string v = ui_parity::lower_ascii(ui_parity::trim(text));
    if (v == "1" || v == "true" || v == "yes" || v == "on") return true;
    if (v == "0" || v == "false" || v == "no" || v == "off") return false;
    if (issues)
        issues->push_back({field, SettingsIssueCode::invalid_bool, false,
                           "'" + text + "' is not a boolean setting; using " +
                               encode_bool_setting(fallback)});
    return fallback;
}

inline std::map<std::string, std::string> sanitize_category_paths(
        const std::map<std::string, std::string>& paths,
        std::vector<SettingsIssue>* issues = nullptr) {
    std::map<std::string, std::string> out;
    for (const auto& entry : paths) {
        std::string category = ui_parity::trim(entry.first);
        std::string folder = ui_parity::trim(entry.second);
        if (category.empty() || folder.empty() ||
            ui_parity::has_control(entry.first) ||
            ui_parity::has_control(entry.second)) {
            if (issues)
                issues->push_back(
                    {kCategoryPathsKey,
                     SettingsIssueCode::category_path_entry_dropped, false,
                     "category_paths entry for '" + entry.first + "' dropped "
                     "(empty category/folder or control characters)"});
            continue;
        }
        out[category] = folder;
    }
    return out;
}

// JSON-object string, keys in map (sorted) order, via native json.h quoting.
inline std::string encode_category_paths(
        const std::map<std::string, std::string>& paths,
        std::vector<SettingsIssue>* issues = nullptr) {
    std::map<std::string, std::string> clean =
        sanitize_category_paths(paths, issues);
    std::string out = "{";
    bool first = true;
    for (const auto& entry : clean) {
        if (!first) out += ",";
        first = false;
        out += json_quote(entry.first) + ":" + json_quote(entry.second);
    }
    return out + "}";
}

inline std::map<std::string, std::string> decode_category_paths(
        const std::string& text, std::vector<SettingsIssue>* issues = nullptr) {
    std::map<std::string, std::string> out;
    if (ui_parity::trim(text).empty()) return out;  // key absent / never set
    Json root;
    if (!JsonParser(text).parse(root)) {
        if (issues)
            issues->push_back({kCategoryPathsKey,
                               SettingsIssueCode::invalid_category_paths_json,
                               true,
                               "category_paths is not valid JSON; treated "
                               "as empty (do not overwrite the stored value "
                               "until this is repaired on purpose)"});
        return out;
    }
    if (root.type != Json::Type::object) {
        if (issues)
            issues->push_back({kCategoryPathsKey,
                               SettingsIssueCode::category_paths_not_object,
                               true,
                               "category_paths must be a JSON object of "
                               "category -> folder; treated as empty"});
        return out;
    }
    for (const auto& entry : root.fields) {
        if (entry.second.type != Json::Type::string) {
            if (issues)
                issues->push_back(
                    {kCategoryPathsKey,
                     SettingsIssueCode::category_path_entry_dropped, false,
                     "category_paths['" + entry.first +
                         "'] is not a string folder; dropped"});
            continue;
        }
        out[entry.first] = entry.second.text;
    }
    return sanitize_category_paths(out, issues);
}

inline std::map<std::string, std::string> encode_settings(
        const CapturePromptSettingsModel& model,
        std::vector<SettingsIssue>* issues = nullptr) {
    return {
        {kShowFileInfoKey, encode_bool_setting(model.show_file_info)},
        {kShowQueuePanelKey, encode_bool_setting(model.show_queue_panel)},
        {kRememberCategoryKey, encode_bool_setting(model.remember_category)},
        {kCategoryPathsKey, encode_category_paths(model.category_paths, issues)},
    };
}

// Missing keys take the Python defaults with no issue; a present-but-invalid
// bool warns and takes its default; an unparseable category_paths is an
// error issue and decodes as {} (see decode_category_paths).
inline CapturePromptSettingsModel decode_settings(
        const std::map<std::string, std::string>& values,
        std::vector<SettingsIssue>* issues = nullptr) {
    CapturePromptSettingsModel model;
    auto find = [&](const char* key) -> const std::string* {
        auto it = values.find(key);
        return it == values.end() ? nullptr : &it->second;
    };
    if (const std::string* v = find(kShowFileInfoKey))
        model.show_file_info = decode_bool_setting(
            *v, default_show_file_info(), kShowFileInfoKey, issues);
    if (const std::string* v = find(kShowQueuePanelKey))
        model.show_queue_panel = decode_bool_setting(
            *v, default_show_queue_panel(), kShowQueuePanelKey, issues);
    if (const std::string* v = find(kRememberCategoryKey))
        model.remember_category = decode_bool_setting(
            *v, default_remember_category(), kRememberCategoryKey, issues);
    if (const std::string* v = find(kCategoryPathsKey))
        model.category_paths = decode_category_paths(*v, issues);
    return model;
}

// Bridge to the ui_parity decision input (manifests_supported stays a
// caller/engine fact, exactly as in CapturePromptSettings).
inline ui_parity::CapturePromptSettings to_ui_parity_settings(
        const CapturePromptSettingsModel& model,
        const std::string& download_dir = "",
        bool manifests_supported = false) {
    ui_parity::CapturePromptSettings settings;
    settings.show_file_info = model.show_file_info;
    settings.show_queue_panel = model.show_queue_panel;
    settings.download_dir = download_dir;
    settings.manifests_supported = manifests_supported;
    return settings;
}

// "Remember" write mirrors app/main.py:2935 (unconditional once the dialog
// returned remember=true); the remember_category master flag only gates
// READING saved paths in _folder, mirrored by remembered_folder_for().
inline bool store_remembered_path(CapturePromptSettingsModel& model,
                                  const std::string& category,
                                  const std::string& folder,
                                  std::vector<SettingsIssue>* issues = nullptr) {
    std::map<std::string, std::string> one = sanitize_category_paths(
        {{category, folder}}, issues);
    if (one.empty()) return false;
    model.category_paths[one.begin()->first] = one.begin()->second;
    return true;
}
inline std::optional<std::string> remembered_folder_for(
        const CapturePromptSettingsModel& model,
        const std::string& category) {
    if (!model.remember_category) return std::nullopt;
    auto it = model.category_paths.find(category);
    if (it == model.category_paths.end() || it->second.empty())
        return std::nullopt;
    return it->second;  // caller checks the folder still exists (isdir)
}

// ---------------------------------------------------------------------------
// Prompt lifecycle: pure state machine
// ---------------------------------------------------------------------------

// pending_prompt: placeholder row committed paused, request queued.
// presented: UI thread has claimed the request (dialog about to show /
// showing). Terminal states are never left; a second answer is rejected.
enum class PromptLifecycle {
    pending_prompt,
    presented,
    accepted_start,
    accepted_later,
    cancelled,
    abandoned,
};
enum class PromptEvent { present, start, later, cancel, abandon };
enum class PromptOutcome { start, later, cancel, abandon };

constexpr int kWmAppOffsetCapturePrompt = 26;  // next free after +25 (see top)

inline const char* prompt_lifecycle_name(PromptLifecycle state) {
    switch (state) {
        case PromptLifecycle::pending_prompt: return "pending_prompt";
        case PromptLifecycle::presented: return "presented";
        case PromptLifecycle::accepted_start: return "accepted_start";
        case PromptLifecycle::accepted_later: return "accepted_later";
        case PromptLifecycle::cancelled: return "cancelled";
        case PromptLifecycle::abandoned: return "abandoned";
    }
    return "pending_prompt";
}
inline bool prompt_state_is_terminal(PromptLifecycle state) {
    return state == PromptLifecycle::accepted_start ||
           state == PromptLifecycle::accepted_later ||
           state == PromptLifecycle::cancelled ||
           state == PromptLifecycle::abandoned;
}
// The placeholder row must remain paused (never auto-started) in these
// states: still awaiting an answer, answered "later", or abandoned.
inline bool placeholder_must_stay_paused(PromptLifecycle state) {
    return state == PromptLifecycle::pending_prompt ||
           state == PromptLifecycle::presented ||
           state == PromptLifecycle::accepted_later ||
           state == PromptLifecycle::abandoned;
}
inline bool placeholder_should_be_removed(PromptLifecycle state) {
    return state == PromptLifecycle::cancelled;
}
inline PromptLifecycle lifecycle_for_outcome(PromptOutcome outcome) {
    switch (outcome) {
        case PromptOutcome::start: return PromptLifecycle::accepted_start;
        case PromptOutcome::later: return PromptLifecycle::accepted_later;
        case PromptOutcome::cancel: return PromptLifecycle::cancelled;
        case PromptOutcome::abandon: return PromptLifecycle::abandoned;
    }
    return PromptLifecycle::abandoned;
}
inline PromptOutcome outcome_for_choice(ui_parity::CapturePromptChoice choice) {
    switch (choice) {
        case ui_parity::CapturePromptChoice::start: return PromptOutcome::start;
        case ui_parity::CapturePromptChoice::later: return PromptOutcome::later;
        case ui_parity::CapturePromptChoice::cancel: return PromptOutcome::cancel;
    }
    return PromptOutcome::cancel;
}

// Returns nullopt for every illegal transition (terminal state, or a second
// present). Abandon is reachable from both non-terminal states and, like
// later, keeps the placeholder paused.
inline std::optional<PromptLifecycle> next_prompt_state(PromptLifecycle state,
                                                        PromptEvent event) {
    if (prompt_state_is_terminal(state)) return std::nullopt;
    switch (event) {
        case PromptEvent::present:
            if (state == PromptLifecycle::pending_prompt)
                return PromptLifecycle::presented;
            return std::nullopt;
        case PromptEvent::start: return PromptLifecycle::accepted_start;
        case PromptEvent::later: return PromptLifecycle::accepted_later;
        case PromptEvent::cancel: return PromptLifecycle::cancelled;
        case PromptEvent::abandon: return PromptLifecycle::abandoned;
    }
    return std::nullopt;
}

// What main.cpp's Store callbacks must do with the placeholder row.
enum class PlaceholderAction {
    none,                    // still pending/presented
    queue_and_start,         // status 'queued', then notify scheduler
    keep_paused_store_fields,  // later/bypassed edits, status stays 'paused'
    delete_placeholder,      // cancel: remove the placeholder row
    keep_paused_abandoned,   // timeout/gone UI: touch nothing, stays paused
};
inline PlaceholderAction placeholder_action_for(PromptLifecycle state) {
    switch (state) {
        case PromptLifecycle::pending_prompt:
        case PromptLifecycle::presented: return PlaceholderAction::none;
        case PromptLifecycle::accepted_start:
            return PlaceholderAction::queue_and_start;
        case PromptLifecycle::accepted_later:
            return PlaceholderAction::keep_paused_store_fields;
        case PromptLifecycle::cancelled:
            return PlaceholderAction::delete_placeholder;
        case PromptLifecycle::abandoned:
            return PlaceholderAction::keep_paused_abandoned;
    }
    return PlaceholderAction::none;
}

// ---------------------------------------------------------------------------
// Sanitized request facts + probe-result slot
// ---------------------------------------------------------------------------
// Credentials are not representable in a request: PromptFields (the only
// capture facts carried) has no cookie/header-value string field beyond the
// sanitized allowlist in safe_headers, and dedicated cookies are the bool
// has_dedicated_cookies only (the value stays in main.cpp's Capture/Row).
// make_prompt_request re-sanitizes defensively so a hand-built decision
// cannot smuggle Cookie/Authorization into the queue or the dialog.

inline ui_parity::PromptFields sanitized_prompt_fields(
        ui_parity::PromptFields fields) {
    fields.safe_headers =
        ui_parity::sanitized_prompt_headers(fields.safe_headers);
    fields.url_editable = false;  // Python: dialog URL result is the original
    return fields;
}

struct ProbeFacts {
    bool requested = false;
    bool completed = false;
    std::int64_t size_bytes = 0;
    std::string size_display;  // caller-formatted; "" = unknown/em dash
};

// Thread-safe result slot a producer-spawned probe worker fills via
// run_probe_callback. The posting thread never runs the callback: doing so
// would block the host ack on network I/O.
class ProbeResultSlot {
public:
    void set(ProbeFacts facts) {
        std::lock_guard<std::mutex> lock(mutex_);
        facts_ = std::move(facts);
        ready_ = true;
    }
    bool ready() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return ready_;
    }
    ProbeFacts get() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return facts_;
    }

private:
    mutable std::mutex mutex_;
    ProbeFacts facts_;
    bool ready_ = false;
};

using ProbeCallback =
    std::function<ProbeFacts(const ui_parity::PromptFields&)>;

// Runs `callback` (meant for a worker thread the producer owns) and stores
// its result in the slot. The UI thread only reads the slot.
inline void run_probe_callback(const ProbeCallback& callback,
                               const ui_parity::PromptFields& fields,
                               const std::shared_ptr<ProbeResultSlot>& slot) {
    if (!slot) return;
    ProbeFacts facts;
    facts.requested = true;
    if (callback) facts = callback(fields);
    facts.requested = true;
    slot->set(std::move(facts));
}

struct PromptRequest {
    std::int64_t placeholder_job_id = 0;  // committed paused native_jobs id
    std::string capture_id;               // dedup/trace only, never a secret
    ui_parity::CapturePromptDecision decision;  // prompt_required, sanitized
    std::vector<std::string> category_choices;
    std::vector<std::string> queue_choices;
    std::shared_ptr<ProbeResultSlot> probe_slot;
    PromptLifecycle state = PromptLifecycle::pending_prompt;
    std::uint64_t sequence = 0;        // assigned by the queue on post()
    std::int64_t posted_at_epoch = 0;  // caller clock; timeouts compare to it

    const ui_parity::PromptFields& fields() const { return decision.fields; }
};

// Nullopt when there is no persisted placeholder to prompt for, or the
// decision does not actually require a prompt (auto-accept/reject paths
// never enter this queue).
inline std::optional<PromptRequest> make_prompt_request(
        std::int64_t placeholder_job_id,
        ui_parity::CapturePromptDecision decision,
        std::vector<std::string> category_choices = {},
        std::vector<std::string> queue_choices = {},
        std::shared_ptr<ProbeResultSlot> probe_slot = nullptr,
        std::string capture_id = "") {
    if (placeholder_job_id <= 0 || !decision.prompt_required())
        return std::nullopt;
    PromptRequest request;
    request.placeholder_job_id = placeholder_job_id;
    request.capture_id = std::move(capture_id);
    decision.fields = sanitized_prompt_fields(decision.fields);
    request.decision = std::move(decision);
    request.category_choices = std::move(category_choices);
    request.queue_choices = std::move(queue_choices);
    request.probe_slot = probe_slot ? std::move(probe_slot)
                                    : std::make_shared<ProbeResultSlot>();
    request.state = PromptLifecycle::pending_prompt;
    request.probe_slot->set(ProbeFacts{request.decision.fields.probe_size_on_prompt,
                                       false, 0, ""});
    return request;
}

// ---------------------------------------------------------------------------
// Decision results + callback application (Store glue lives in main.cpp)
// ---------------------------------------------------------------------------

struct PromptDecisionResult {
    std::int64_t placeholder_job_id = 0;
    std::uint64_t sequence = 0;
    PromptOutcome outcome = PromptOutcome::abandon;
    PromptLifecycle state = PromptLifecycle::abandoned;
    // For abandon this carries the untouched original fields (paused) with
    // remember=false, so callers apply it uniformly as keep-paused.
    ui_parity::CaptureAcceptance acceptance;
    bool remember_category_path = false;
};

inline PromptDecisionResult decision_result_for(
        const PromptRequest& request, ui_parity::CapturePromptChoice choice,
        const ui_parity::PromptFields& edited, bool remember_checked = false) {
    PromptDecisionResult result;
    result.placeholder_job_id = request.placeholder_job_id;
    result.sequence = request.sequence;
    result.outcome = outcome_for_choice(choice);
    result.state = lifecycle_for_outcome(result.outcome);
    ui_parity::PromptFields clean = sanitized_prompt_fields(edited);
    result.acceptance = ui_parity::apply_capture_prompt_choice(
        request.decision, choice, clean, remember_checked);
    result.remember_category_path = result.acceptance.remember_category_path;
    return result;
}

inline PromptDecisionResult abandoned_result_for(const PromptRequest& request) {
    PromptDecisionResult result;
    result.placeholder_job_id = request.placeholder_job_id;
    result.sequence = request.sequence;
    result.outcome = PromptOutcome::abandon;
    result.state = PromptLifecycle::abandoned;
    result.acceptance = ui_parity::apply_capture_prompt_choice(
        request.decision, ui_parity::CapturePromptChoice::later,
        request.fields(), false);
    result.remember_category_path = false;
    return result;
}

struct PromptOutcomeCallbacks {
    // main.cpp Store glue, all on the UI thread. Return false = not
    // persisted; the caller must surface/retry rather than assume applied.
    std::function<bool(std::int64_t, const ui_parity::CaptureAcceptance&)>
        on_start;   // UPDATE edited fields, status='queued', notify scheduler
    std::function<bool(std::int64_t, const ui_parity::CaptureAcceptance&)>
        on_later;   // UPDATE edited fields, status stays 'paused'
    std::function<bool(std::int64_t)> on_cancel;  // DELETE placeholder row
    std::function<bool(const std::string& category, const std::string& dest_dir)>
        on_remember_category_path;  // persist category_paths setting
};

struct AppliedOutcome {
    bool callback_invoked = false;
    bool callback_ok = false;
    bool remember_invoked = false;
    bool remember_ok = false;  // failure never undoes start/later (Python
                               // saves config last, app/main.py:2934-2936)
    PromptLifecycle state = PromptLifecycle::abandoned;
};

// Applies one result through the callbacks. Action derives purely from the
// lifecycle: start queues, later stores fields paused, cancel deletes,
// abandon touches the row not at all (and never remembers a path).
inline AppliedOutcome apply_prompt_outcome(
        const PromptDecisionResult& result,
        const PromptOutcomeCallbacks& callbacks) {
    AppliedOutcome applied;
    applied.state = result.state;
    switch (placeholder_action_for(result.state)) {
        case PlaceholderAction::queue_and_start:
            if (callbacks.on_start) {
                applied.callback_invoked = true;
                applied.callback_ok =
                    callbacks.on_start(result.placeholder_job_id,
                                         result.acceptance);
            }
            break;
        case PlaceholderAction::keep_paused_store_fields:
            if (callbacks.on_later) {
                applied.callback_invoked = true;
                applied.callback_ok =
                    callbacks.on_later(result.placeholder_job_id,
                                         result.acceptance);
            }
            break;
        case PlaceholderAction::delete_placeholder:
            if (callbacks.on_cancel) {
                applied.callback_invoked = true;
                applied.callback_ok =
                    callbacks.on_cancel(result.placeholder_job_id);
            }
            break;
        case PlaceholderAction::keep_paused_abandoned:
        case PlaceholderAction::none:
            break;  // by design: no Store call, placeholder stays paused
    }
    if (result.remember_category_path &&
        result.state != PromptLifecycle::abandoned &&
        result.state != PromptLifecycle::cancelled &&
        callbacks.on_remember_category_path) {
        applied.remember_invoked = true;
        applied.remember_ok = callbacks.on_remember_category_path(
            result.acceptance.category, result.acceptance.dest_dir);
    }
    return applied;
}

// ---------------------------------------------------------------------------
// Thread-safe prompt queue (producers: pipe threads; consumer: UI thread)
// ---------------------------------------------------------------------------
// FIFO by sequence. post() is the only producer entry point and never runs
// probe callbacks or blocks on the UI. drain_one() claims the front request
// (pending_prompt -> presented) into an in-flight set; exactly one of
// complete()/abandon*() may then resolve it. A request still queued or
// in-flight at abandon time resolves as abandoned: the persisted paused
// placeholder is left exactly as committed.

class PromptRequestQueue {
public:
    // Returns the assigned sequence (>0), or 0 when the request is invalid
    // or a live (pending/presented) request for the same placeholder job
    // already exists. `now_epoch` stamps the request for abandon_timed_out.
    std::uint64_t post(PromptRequest request, std::int64_t now_epoch = 0) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (request.placeholder_job_id <= 0 ||
            !request.decision.prompt_required())
            return 0;
        if (find_locked(request.placeholder_job_id) != nullptr) return 0;
        request.decision.fields =
            sanitized_prompt_fields(request.decision.fields);
        request.state = PromptLifecycle::pending_prompt;
        request.sequence = next_sequence_++;
        if (now_epoch > 0) request.posted_at_epoch = now_epoch;
        std::uint64_t sequence = request.sequence;
        pending_.push_back(std::move(request));
        return sequence;
    }

    // UI thread: claim the oldest pending request. Its probe snapshot (if a
    // worker already filled the slot) is folded into fields so the dialog
    // builder's size_display/supplied size are current at show time.
    std::optional<PromptRequest> drain_one() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (pending_.empty()) return std::nullopt;
        PromptRequest request = std::move(pending_.front());
        pending_.pop_front();
        fold_probe_locked(request);
        request.state = PromptLifecycle::presented;
        std::uint64_t sequence = request.sequence;
        in_flight_.emplace(sequence, request);
        return request;
    }

    std::vector<PromptRequest> drain_all(std::size_t max_count = 1024) {
        std::vector<PromptRequest> out;
        while (out.size() < max_count) {
            std::optional<PromptRequest> one = drain_one();
            if (!one) break;
            out.push_back(std::move(*one));
        }
        return out;
    }

    // UI thread, after the dialog answers. Nullopt for unknown/already
    // resolved sequences (double-answer is rejected, never re-applied).
    std::optional<PromptDecisionResult> complete(
            std::uint64_t sequence, ui_parity::CapturePromptChoice choice,
            const ui_parity::PromptFields& edited,
            bool remember_checked = false) {
        std::lock_guard<std::mutex> lock(mutex_);
        auto it = in_flight_.find(sequence);
        if (it == in_flight_.end()) return std::nullopt;
        PromptRequest request = it->second;
        in_flight_.erase(it);
        return decision_result_for(request, choice, edited, remember_checked);
    }

    std::optional<PromptDecisionResult> abandon(std::uint64_t sequence) {
        std::lock_guard<std::mutex> lock(mutex_);
        auto it = in_flight_.find(sequence);
        if (it != in_flight_.end()) {
            PromptDecisionResult result = abandoned_result_for(it->second);
            in_flight_.erase(it);
            return result;
        }
        for (auto dit = pending_.begin(); dit != pending_.end(); ++dit) {
            if (dit->sequence == sequence) {
                PromptDecisionResult result = abandoned_result_for(*dit);
                pending_.erase(dit);
                return result;
            }
        }
        return std::nullopt;
    }

    // Timeout sweep (UI timer or shutdown). Age is measured against the
    // caller-supplied clock, never a hidden one. timeout<=0 disables.
    std::vector<PromptDecisionResult> abandon_timed_out(
            std::int64_t now_epoch, std::int64_t timeout_seconds) {
        std::vector<PromptDecisionResult> out;
        if (timeout_seconds <= 0) return out;
        std::lock_guard<std::mutex> lock(mutex_);
        auto timed_out = [&](const PromptRequest& r) {
            return r.posted_at_epoch > 0 &&
                   now_epoch - r.posted_at_epoch >= timeout_seconds;
        };
        for (auto it = pending_.begin(); it != pending_.end();) {
            if (timed_out(*it)) {
                out.push_back(abandoned_result_for(*it));
                it = pending_.erase(it);
            } else {
                ++it;
            }
        }
        for (auto it = in_flight_.begin(); it != in_flight_.end();) {
            if (timed_out(it->second)) {
                out.push_back(abandoned_result_for(it->second));
                it = in_flight_.erase(it);
            } else {
                ++it;
            }
        }
        return out;
    }

    // UI closing / app shutdown: every outstanding request is abandoned;
    // every placeholder row stays paused exactly as persisted.
    std::vector<PromptDecisionResult> abandon_all() {
        std::lock_guard<std::mutex> lock(mutex_);
        std::vector<PromptDecisionResult> out;
        for (const PromptRequest& r : pending_)
            out.push_back(abandoned_result_for(r));
        for (const auto& entry : in_flight_)
            out.push_back(abandoned_result_for(entry.second));
        pending_.clear();
        in_flight_.clear();
        return out;
    }

    std::optional<PromptRequest> peek_pending() const {
        std::lock_guard<std::mutex> lock(mutex_);
        if (pending_.empty()) return std::nullopt;
        return pending_.front();
    }
    bool contains(std::int64_t placeholder_job_id) const {
        std::lock_guard<std::mutex> lock(mutex_);
        return find_locked(placeholder_job_id) != nullptr;
    }
    std::size_t pending_count() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return pending_.size();
    }
    std::size_t in_flight_count() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return in_flight_.size();
    }
    std::size_t outstanding_count() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return pending_.size() + in_flight_.size();
    }

private:
    const PromptRequest* find_locked(std::int64_t job_id) const {
        for (const PromptRequest& r : pending_)
            if (r.placeholder_job_id == job_id) return &r;
        for (const auto& entry : in_flight_)
            if (entry.second.placeholder_job_id == job_id) return &entry.second;
        return nullptr;
    }
    static void fold_probe_locked(PromptRequest& request) {
        if (!request.probe_slot || !request.probe_slot->ready()) return;
        ProbeFacts facts = request.probe_slot->get();
        if (!facts.completed) return;
        if (facts.size_bytes > 0) {
            request.decision.fields.size_known = true;
            request.decision.fields.supplied_file_size = facts.size_bytes;
        }
    }

    mutable std::mutex mutex_;
    std::deque<PromptRequest> pending_;
    std::map<std::uint64_t, PromptRequest> in_flight_;
    std::uint64_t next_sequence_ = 1;
};

}  // namespace capture_prompt_service
