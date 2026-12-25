#pragma once
#include "native_theme_controls.h"
#include "completion_actions.h"
#include <cstdio>
#include <cstdlib>

// Win32 dialogs + pure helpers for the remaining Python UI surfaces that
// ui_dialogs.h / ui_windows.h do not cover. Header-only and self-contained,
// following the same custom-window pattern as those headers: each modal
// dialog registers its own window class once, disables the parent for a
// modal message loop that consumes WM_QUIT (posted by the dialog's
// WM_DESTROY handler, so the outer app loop never sees it), pumps
// IsDialogMessageW, and treats WM_CLOSE / Esc / Cancel identically (the
// two documented exceptions are File Properties, whose Python close means
// "save", and the two modeless windows -- progress and drop target).
// No Store, SQLite, network or registry access happens here: callers pass
// plain display strings in and receive plain data out. main.cpp is NOT
// wired to these dialogs yet; the header comment at each section states
// the exact integration point for the next wave.
//
// Python behaviours mirrored (live code wins; line refs to that code):
//  1. BatchDialog (app/dialogs.py:415-479): "Add batch download", URL
//     list filtered to lines starting http:// or https:// (lowercase
//     literals only), or a '#'/'{#}' pattern expanded over From..To with
//     str(i) substitution -- there is NO zero-padding in live Python
//     (dialogs.py:467), so "file{#}.ext" over 1..3 is file1/file2/file3,
//     and a pattern with no '#' yields the same URL repeated. Non-numeric
//     range -> "Pattern range must be numbers."; last<first or
//     last-first>10000 -> "Use a range of at most 10,000 URLs."; no URLs
//     -> "Enter at least one HTTP(S) URL.". Category combobox values in
//     dialogs.py:440-441 order, queue combobox from the caller's queue
//     list, "Start immediately (otherwise add paused)" unchecked.
//  2. FilePropertiesDialog (app/main.py:556-656): title "File Properties",
//     Type "XX File"/"File" from the last-dot extension uppercased,
//     Status str.capitalize(), Size "Unknown" or "<size> (<n> bytes)",
//     readonly Save To with a Move button enabled only for
//     queued/paused/error/canceled/completed, readonly Address, editable
//     Description, source-page label ("Not recorded" when empty, link
//     click when http(s)), readonly Referer (first case-insensitive
//     "referer" header), Open enabled only when completed. Closing the
//     window SAVES (WM_DELETE_WINDOW -> _save, main.py:633), and Open
//     saves too after opening (647-649); there is no Cancel button.
//  3. DownloadProgressDialog (app/main.py:770-1013) with the pure model
//     in app/progress.py (segment_spans, ConnectionSlots): a MODELESS
//     window titled "<pct>% <filename>", tabs "Download status" /
//     "Speed Limiter" / "Options on completion" (the last two only show
//     the Python info texts), rows Status/File size/Downloaded/Transfer
//     rate/Time left/Resume capability, a determinate bar, per-connection
//     segment bar + N./Downloaded/Info slots, "<< Hide details" /
//     "Show details >>" resizing 720x520 <-> 540x300, Pause/Start and a
//     Cancel that pauses a queued/downloading task and HIDES the window
//     (WM_DELETE_WINDOW -> withdraw, main.py:858). Rate/ETA are held
//     across stalled ticks exactly as update_from does (935-947).
//     main.cpp integration: keep one ProgressWindow per task id; call
//     refresh_progress_window() from the existing per-tick UI refresh
//     (it only touches controls, and skips every SetWindowText/ListView
//     rewrite when the presenter signature is unchanged); never recreate
//     controls per tick. The Pause/Cancel button callbacks are supplied
//     by main.cpp in ProgressDialogInput (pause/resume the Store row,
//     then let the next tick refresh the label).
//  4. ColumnsDialog (app/dialogs.py:1371-1452): "Customize columns",
//     " ✓  <heading padded to 18> <width>px" rows over COLUMNS[1:]
//     (main.py:66) with HEADINGS (main.py:67-72), Show / Hide, Move up,
//     Move down, Width: + Set with max(35, int(...)) and silent no-op on
//     non-numeric text (1435-1444). OK returns (visible in entry order,
//     {name: width}) and full_order is kept beside it (1447-1451 -- the
//     caller reads dialog.full_order, main.py:3658).
//  5. ToolbarDialog (app/dialogs.py:1455-1514): "Customize toolbar", hint
//     "Check the buttons to show. Use Move Up / Move Down to change their
//     order.", Show / Hide + Move up/down; OK returns (shown, full order).
//     Toolbar SIZE is not in this dialog in Python: it is the View >
//     Toolbar menu (main.py:1913-1916: Large Buttons 1.15, Small Buttons
//     0.85, Default size 1.0, stored as config toolbar_scale); the native
//     dialog carries it as a combo so one dialog covers both, and the
//     result reports the scale for the caller to persist identically.
//     _toolbar_layout (main.py:1640-1649) is mirrored as a pure helper.
//  6. CategoryDialog (app/dialogs.py:1553-1583) + manage_categories
//     (app/main.py:3701-3721): "Category Properties", Name:/Extensions:/
//     Folder: fields, hint "Folder is relative to the base download
//     directory.", _ok strips all three and does NO other validation;
//     manage_categories silently discards an empty name (3716-3717) and
//     stores the dict under the (possibly renamed) name, leaving any old
//     entry in place. Both quirks are preserved and documented below.
//  7. DropTarget (app/dialogs.py:1803-1826) + show_drop_target
//     (app/main.py:3519-3537): a small TOPMOST modeless singleton titled
//     "MyDM drop target", label "Paste or type download links (one per
//     line):", an "Add downloads" button; re-showing lifts the existing
//     window; destroying it collects result urls (only set by Add) and
//     the caller enqueues them immediately. Native drag-and-drop: there
//     is no Tk equivalent -- main.cpp must add DragAcceptFiles(window,
//     TRUE) and a WM_DROPFILES handler (DragQueryFileW) that feeds dropped
//     text/.url paths/text files into the same enqueue path; see the
//     section comment.
//  8. export_jobs/import_jobs (app/main.py:3438-3497): text lines are
//     url<TAB>filename<TAB>category<TAB>description; MyDM JSON is a list
//     of {url, filename, dest_dir, category, description, source_url,
//     queue} objects written with json.dump(indent=2). Text import reads
//     only field 1; JSON import keeps items whose url starts http(s)://
//     and resolves filename/dest/category/queue/source/description at
//     add time (3482-3496), ending with status "Imported N download(s)".
//     The native import parser is deliberately more tolerant than
//     Python's all-or-nothing json.load: bad items are skipped and
//     counted (the task requirement); malformed JSON still fails whole.
//  9. Help texts (app/main.py:3832-3865, 3939-3952, menu order at
//     1928-1940): exact titles/bodies for Help contents, Tutorials (an
//     alias of Help contents), Scheduler and queues, Grabber Help, Tip
//     of the Day, MyDM Home Page, Contact Support (an alias of Home
//     Page), Tell a Friend, and About (built from caller-supplied
//     version/channel/IPC/downloads facts, mirroring about()).
// 10. FontDialog (app/dialogs.py:1517-1550): "Choose Font", Font family:/
//     Point size: fields, size must be 6..32 ("Enter a size between 6
//     and 32."), result {family, size}. Defaults come from the caller in
//     Python (main.py:3750-3751: family "Tahoma", size 8). The native
//     dialog uses CHOOSEFONTW and falls back to a custom modal dialog
//     with the Python fields when ChooseFontW fails to initialize.

#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <commctrl.h>
#include <commdlg.h>

#include "json.h"
#include "dpi_scale.h"
#include "dialog_layout.h"
#include "ui_dialogs.h"
#include "ui_parity.h"

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace ui_dialogs2 {

// ---------------------------------------------------------------------------
// Shared pure helpers (also exercised by the compile harness without
// opening windows; the show_* functions below are the only Win32 entries).
// ---------------------------------------------------------------------------

inline std::string trim_text(const std::string& s) {
    return ui_parity::trim(s);
}

// Strict whole-text integer parse (surrounding whitespace and one leading
// sign allowed, mirroring Python int() for the value ranges used here).
inline bool parse_int_text(const std::string& raw, std::int64_t& out) {
    std::string s = trim_text(raw);
    if (s.empty()) return false;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<std::int64_t>(v);
    return true;
}

// core/utils.py format_size: "0 B" for empty/negative, whole bytes below
// 1 KiB, two decimals above (identical rule to ui_dialogs.h).
inline std::string format_size_display(std::int64_t bytes) {
    if (bytes <= 0) return "0 B";
    static const char* units[] = {"B", "KB", "MB", "GB", "TB"};
    double value = static_cast<double>(bytes);
    int i = 0;
    while (value >= 1024.0 && i < 4) {
        value /= 1024.0;
        ++i;
    }
    char buf[32];
    if (i == 0)
        std::snprintf(buf, sizeof(buf), "%.0f %s", value, units[i]);
    else
        std::snprintf(buf, sizeof(buf), "%.2f %s", value, units[i]);
    return buf;
}

inline std::string format_speed_display(double bytes_per_second) {
    // core/utils.py format_speed == format_size(n) + "/s".
    std::int64_t whole = bytes_per_second <= 0
                             ? 0
                             : static_cast<std::int64_t>(bytes_per_second);
    return format_size_display(whole) + "/s";
}

// core/utils.py format_eta: "0 sec" for None/inf/negative/zero, else the
// non-zero "N h"/"N min"/"N sec" parts joined with spaces.
inline std::string format_eta_display(double seconds) {
    if (!std::isfinite(seconds) || seconds <= 0) return "0 sec";
    std::int64_t total = static_cast<std::int64_t>(seconds);
    if (total <= 0) return "0 sec";
    std::int64_t h = total / 3600;
    std::int64_t m = (total % 3600) / 60;
    std::int64_t s = total % 60;
    std::string out;
    auto part = [&out](std::int64_t v, const char* unit) {
        if (!out.empty()) out += ' ';
        out += std::to_string(v) + unit;
    };
    if (h) part(h, " h");
    if (m) part(m, " min");
    if (s || out.empty()) part(s, " sec");
    return out;
}

inline std::vector<std::string> split_lines(const std::string& text) {
    std::vector<std::string> out;
    size_t pos = 0;
    while (pos <= text.size()) {
        size_t nl = text.find('\n', pos);
        std::string line = text.substr(
            pos, nl == std::string::npos ? nl : nl - pos);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        out.push_back(line);
        if (nl == std::string::npos) break;
        pos = nl + 1;
    }
    return out;
}

// Python startswith(("http://", "https://")) on the stripped line: the
// lowercase literals only, exactly as dialogs.py:471/1825 and
// main.py:3472/3477 test them.
inline bool line_is_http_url(const std::string& stripped_line) {
    return stripped_line.rfind("http://", 0) == 0 ||
           stripped_line.rfind("https://", 0) == 0;
}

// Lines of `text`, stripped, kept only when they start http(s)://.
inline std::vector<std::string> parse_url_lines(const std::string& text) {
    std::vector<std::string> out;
    for (const std::string& line : split_lines(text)) {
        std::string s = trim_text(line);
        if (line_is_http_url(s)) out.push_back(s);
    }
    return out;
}

inline std::string join_strings(const std::vector<std::string>& items,
                                const char* sep) {
    std::string out;
    for (const std::string& item : items) {
        if (!out.empty()) out += sep;
        out += item;
    }
    return out;
}

// ASCII str.capitalize(): first character upper, the rest lower
// (main.py:587 task.status.capitalize()).
inline std::string capitalize_ascii(const std::string& s) {
    if (s.empty()) return s;
    std::string out = s;
    out[0] = static_cast<char>(std::toupper(static_cast<unsigned char>(out[0])));
    for (size_t i = 1; i < out.size(); ++i)
        out[i] = static_cast<char>(std::tolower(static_cast<unsigned char>(out[i])));
    return out;
}

// "{n:,}" with thousands commas (main.py:589 f"({size:,} bytes)").
inline std::string format_thousands(std::int64_t value) {
    std::string digits = std::to_string(value);
    bool negative = !digits.empty() && digits[0] == '-';
    if (negative) digits.erase(0, 1);
    std::string out;
    int group = 0;
    for (size_t i = digits.size(); i-- > 0;) {
        if (group == 3) {
            out = "," + out;
            group = 0;
        }
        out = digits[i] + out;
        ++group;
    }
    return negative ? "-" + out : out;
}

inline std::string replace_all(std::string text, const std::string& from,
                               const std::string& to) {
    if (from.empty()) return text;
    size_t pos = 0;
    while ((pos = text.find(from, pos)) != std::string::npos) {
        text.replace(pos, from.size(), to);
        pos += to.size();
    }
    return text;
}

// ---------------------------------------------------------------------------
// 1. Batch download (app/dialogs.py:415-479)
// ---------------------------------------------------------------------------

inline const std::array<const char*, 7>& batch_category_choices() {
    static const std::array<const char*, 7> choices = {
        "General", "Video", "Music", "Compressed",
        "Programs", "Documents", "Images"};
    return choices;
}

struct BatchDialogInput {
    std::string urls_text;
    std::string pattern;
    std::string first_text = "1";
    std::string last_text = "10";
    std::string category = "General";
    std::string queue = "Default";
    std::vector<std::string> queue_choices;  // empty -> just `queue`
    bool start_now = false;
};

// Raw control texts, mirroring what the Win32 controls hold.
struct BatchValues {
    std::string urls_text;
    std::string pattern;
    std::string first_text = "1";
    std::string last_text = "10";
    std::string category = "General";
    std::string queue = "Default";
    bool start_now = false;
};

inline BatchValues batch_values_from_input(const BatchDialogInput& in) {
    BatchValues v;
    v.urls_text = in.urls_text;
    v.pattern = in.pattern;
    v.first_text = in.first_text;
    v.last_text = in.last_text;
    v.category = in.category.empty() ? std::string("General") : in.category;
    v.queue = in.queue.empty() ? std::string("Default") : in.queue;
    v.start_now = in.start_now;
    return v;
}

struct BatchDialogResult {
    bool accepted = false;
    std::vector<std::string> urls;
    std::string category = "General";
    std::string queue = "Default";
    bool start_now = false;  // "start immediately" vs add paused
    std::string error;       // exact Python wording, "" when accepted
};

// Expand a '#'/'{#}' pattern exactly like dialogs.py:467-468: for each i
// in [first, last], replace "{#}" with str(i) first, then "#". No
// zero-padding exists in live Python, so a caller wanting padded names
// must put the literal padding in the pattern itself. A pattern without
// any marker repeats unchanged (count still bounded by the range rules).
inline bool expand_numbered_pattern(const std::string& pattern,
                                    std::int64_t first, std::int64_t last,
                                    std::vector<std::string>& out,
                                    std::string& error) {
    out.clear();
    error.clear();
    if (last < first || last - first > 10000) {
        error = "Use a range of at most 10,000 URLs.";
        return false;
    }
    for (std::int64_t i = first;; ++i) {
        std::string n = std::to_string(i);
        out.push_back(replace_all(replace_all(pattern, "{#}", n), "#", n));
        if (i == last) break;
    }
    return true;
}

// Collect + validate exactly like BatchDialog._ok (dialogs.py:455-479).
// A non-empty (stripped) pattern wins over the URL list and its results
// are NOT http-filtered, also exactly like Python.
inline bool collect_batch(const BatchValues& v, BatchDialogResult& out) {
    out = BatchDialogResult{};
    out.category = v.category;
    out.queue = v.queue;
    out.start_now = v.start_now;
    std::string pattern = trim_text(v.pattern);
    std::vector<std::string> urls;
    if (!pattern.empty()) {
        std::int64_t first = 0, last = 0;
        if (!parse_int_text(v.first_text, first) ||
            !parse_int_text(v.last_text, last)) {
            out.error = "Pattern range must be numbers.";
            return false;
        }
        if (!expand_numbered_pattern(pattern, first, last, urls, out.error))
            return false;
    } else {
        urls = parse_url_lines(v.urls_text);
    }
    if (urls.empty()) {
        out.error = "Enter at least one HTTP(S) URL.";
        return false;
    }
    out.urls = std::move(urls);
    out.accepted = true;
    return true;
}

// ---------------------------------------------------------------------------
// 2. File Properties (app/main.py:556-656)
// ---------------------------------------------------------------------------

struct FilePropertiesInput {
    std::string filename;
    std::string status;  // raw task status ("completed", "downloading", ...)
    std::int64_t total_size = 0;
    std::string final_path;  // empty -> join(dest_dir, filename)
    std::string dest_dir;
    std::string url;
    std::string description;
    std::string source_url;
    // Saved outcome fields (Phase 2): last attempt timestamp (epoch seconds,
    // 0 = never tried), why paused ("user"/"queue"/"interrupted"), retry
    // state, and the last terminal error detail.
    double last_attempt_at = 0.0;
    std::string pause_reason;
    int retry_count = 0;
    double next_retry_at = 0.0;
    int max_retries = 0;
    bool limit_retries = true;
    std::string error_code;
    std::string error_message;
    std::map<std::string, std::string> headers;  // Referer read from here
    // Optional seam mirroring _move/_open of main.py:640-649. When set,
    // the Move button calls move_callback(ctx, new_path) and, on true,
    // shows new_path in the (still readonly) Save To field and stays
    // open, like _move. open_url_callback fires on a source-link click.
    void* callback_context = nullptr;
    bool (*move_callback)(void* ctx, std::string& new_path) = nullptr;
    void (*open_url_callback)(void* ctx, const std::string& url) = nullptr;
};

struct FilePropertiesResult {
    bool saved = false;  // closed via OK/close/Open (Python _save runs)
    bool open_requested = false;
    std::string description;  // stripped
    bool description_changed = false;
};

// os.path.splitext(filename)[1].lstrip(".") uppercased + " File", or
// "File" when there is no extension (main.py:585-586). A leading dot is
// not an extension, like splitext.
inline std::string file_type_display(const std::string& filename) {
    size_t slash = filename.find_last_of("/\\");
    size_t dot = filename.find_last_of('.');
    if (dot == std::string::npos ||
        (slash != std::string::npos && dot < slash) || dot == slash + 1 ||
        (slash == std::string::npos && dot == 0))
        return "File";
    std::string ext;
    for (size_t i = dot + 1; i < filename.size(); ++i)
        ext += static_cast<char>(std::toupper(static_cast<unsigned char>(filename[i])));
    return ext.empty() ? std::string("File") : ext + " File";
}

// main.py:589: f"{format_size(size)} ({size:,} bytes)" if size else
// "Unknown".
inline std::string file_size_display(std::int64_t size) {
    if (size == 0) return "Unknown";
    return format_size_display(size) + " (" + format_thousands(size) +
           " bytes)";
}

inline std::string file_save_to_path(const FilePropertiesInput& in) {
    if (!in.final_path.empty()) return in.final_path;
    return ui_parity::join_path(in.dest_dir, in.filename);
}

inline bool file_move_enabled(const std::string& status) {
    // main.py:598-599.
    static const char* enabled[] = {"queued", "paused", "error",
                                    "canceled", "completed"};
    for (const char* s : enabled)
        if (status == s) return true;
    return false;
}

inline bool file_open_enabled(const std::string& status) {
    return status == "completed";  // main.py:630
}

// main.py:622-624: first header whose key lowercases to "referer".
inline std::string referer_from_headers(
        const std::map<std::string, std::string>& headers) {
    for (const auto& entry : headers)
        if (ui_parity::lower_ascii(entry.first) == "referer")
            return entry.second;
    return "";
}

inline std::string source_display_text(const std::string& source_url) {
    return source_url.empty() ? std::string("Not recorded") : source_url;
}

inline bool source_is_link(const std::string& source_url) {
    return line_is_http_url(trim_text(source_url));  // main.py:620
}

// "Last try": the saved last-attempt timestamp rendered as local date/time,
// or "Not tried yet" when the job has never been attempted.
inline std::string file_properties_last_try(double epoch_seconds) {
    if (!(epoch_seconds > 0.0)) return "Not tried yet";
    std::time_t moment = static_cast<std::time_t>(epoch_seconds);
    std::tm local{};
    if (localtime_s(&local, &moment) != 0) return "Not tried yet";
    char buffer[40] = {};
    if (!std::strftime(buffer, sizeof(buffer), "%Y-%m-%d %H:%M", &local))
        return "Not tried yet";
    return buffer;
}

inline const char* http_status_phrase(int status) {
    switch (status) {
    case 400: return "Bad Request";
    case 401: return "Unauthorized";
    case 403: return "Forbidden";
    case 404: return "Not Found";
    case 405: return "Method Not Allowed";
    case 407: return "Proxy Authentication Required";
    case 408: return "Request Timeout";
    case 410: return "Gone";
    case 416: return "Range Not Satisfiable";
    case 425: return "Too Early";
    case 429: return "Too Many Requests";
    case 500: return "Internal Server Error";
    case 502: return "Bad Gateway";
    case 503: return "Service Unavailable";
    case 504: return "Gateway Timeout";
    default: return nullptr;
    }
}

// Human-readable Details for a terminal error, e.g. "HTTP 410 Gone". Adds the
// standard reason phrase after a leading "HTTP <code>" when missing and
// describes known machine codes when no message was stored.
inline std::string file_properties_error_detail(const std::string& code,
                                                const std::string& message) {
    std::string text = trim_text(message);
    if (text.empty()) {
        if (code == "NEEDS_REFRESH")
            return "The download link has expired. Refresh the address and try again.";
        if (code == "AUTH_REQUIRED")
            return "Sign in on the web page, then refresh the address and try again.";
        if (code == "RESUME_UNSUPPORTED")
            return "This server can't resume this file from where it stopped.";
        if (code == "DISK") return "Not enough free disk space.";
        if (code == "IO") return "Could not write the downloaded data to disk.";
        if (code == "INTEGRITY")
            return "The downloaded file failed its integrity check.";
        return code.empty() ? std::string("Download failed.") : code;
    }
    if (text.rfind("HTTP ", 0) == 0) {
        size_t i = 5;
        while (i < text.size() &&
               std::isdigit(static_cast<unsigned char>(text[i])))
            ++i;
        if (i > 5) {
            const int status = std::atoi(text.substr(5, i - 5).c_str());
            const char* phrase = http_status_phrase(status);
            if (phrase) {
                const std::string tail = text.substr(i);
                const std::string expected = std::string(" ") + phrase;
                const bool present =
                    tail.rfind(expected, 0) == 0 &&
                    (tail.size() == expected.size() ||
                     !std::isalnum(static_cast<unsigned char>(
                         tail[expected.size()])));
                if (!present) text = text.substr(0, i) + expected + tail;
            }
        }
    }
    return text;
}

struct FilePropertiesStatusView {
    std::string last_try;
    std::string result;
    std::string details;
    bool show_details = false;
};

inline std::string file_properties_retry_count_text(const FilePropertiesInput& in) {
    if (in.limit_retries && in.max_retries > 0)
        return "(" + std::to_string(in.retry_count) + " of " +
               std::to_string(in.max_retries) + ")";
    return "(" + std::to_string(in.retry_count) + ")";
}

// The bottom-of-dialog summary: Last try (always), Result (saved status plus
// pause/retry reason) and Details (only for terminal errors).
inline FilePropertiesStatusView file_properties_status(
        const FilePropertiesInput& in) {
    FilePropertiesStatusView view;
    view.last_try = file_properties_last_try(in.last_attempt_at);
    if (in.status == "completed") {
        view.result = "Completed";
    } else if (in.status == "downloading" || in.status == "probing") {
        view.result = "Downloading";
    } else if (in.status == "paused") {
        if (in.pause_reason == "queue")
            view.result = "Stopped with queue";
        else if (in.pause_reason == "interrupted")
            view.result = "Interrupted when app closed";
        else
            view.result = "Paused by user";
    } else if (in.status == "canceled" || in.status == "cancelled") {
        view.result = "Cancelled by user";
    } else if (in.status == "queued" || in.status == "awaiting") {
        if (in.status == "queued" && in.retry_count > 0)
            view.result = "Failed and waiting to retry " +
                          file_properties_retry_count_text(in);
        else
            view.result = "Waiting in queue";
    } else if (in.status == "error") {
        if (in.error_code == "NEEDS_REFRESH" ||
            in.error_code == "AUTH_REQUIRED")
            view.result = "Needs refresh";
        else if (in.error_code == "RESUME_UNSUPPORTED")
            view.result = "Resume not supported";
        else if (in.limit_retries && in.max_retries > 0 &&
                 in.retry_count > 0 && in.retry_count >= in.max_retries)
            view.result = "Retries used up";
        else if (in.retry_count > 0 && in.next_retry_at > 0.0)
            view.result = "Failed and waiting to retry " +
                          file_properties_retry_count_text(in);
        else
            view.result = "Failed";
        view.show_details = true;
        view.details = file_properties_error_detail(in.error_code,
                                                    in.error_message);
    } else {
        view.result = capitalize_ascii(in.status.empty() ? "unknown" :
                                       in.status);
    }
    return view;
}

// Dialog client height grows by one row (32px) when Details is shown.
inline int file_properties_dialog_height(const FilePropertiesInput& in) {
    return 428 + (file_properties_status(in).show_details ? 32 : 0);
}

// _save (main.py:651-656): strip; the caller persists only when the
// stripped value differs from the task's stored description.
inline FilePropertiesResult collect_file_properties(
        const FilePropertiesInput& in, const std::string& description_text,
        bool open_requested = false) {
    FilePropertiesResult r;
    r.saved = true;
    r.open_requested = open_requested;
    r.description = trim_text(description_text);
    r.description_changed = r.description != in.description;
    return r;
}

// ---------------------------------------------------------------------------
// 3. Per-download progress dialog (app/main.py:770-1013, app/progress.py)
// ---------------------------------------------------------------------------

struct ProgressSegmentInfo {
    std::int64_t index = 0;
    std::int64_t start = 0;
    std::int64_t current = 0;
    std::string status;  // done/active/pending/error/...
};

// One tick of plain data, mirroring the dict update_from() consumes
// (main.py:913-961). `progress` is a fraction (0.0..1.0) as in
// data["progress"]; speed is bytes/s; eta is seconds.
struct ProgressSnapshot {
    std::string url;
    std::string filename;
    std::string status = "queued";
    std::int64_t size = 0;
    std::int64_t downloaded = 0;
    double progress = 0.0;
    double speed = 0.0;
    // Per-job limiter in bytes/s (Row::speed_limit); 0 = unlimited.
    double speed_limit_bytes = 0.0;
    double eta = 0.0;
    int threads = 1;
    bool ranges = false;
    std::vector<ProgressSegmentInfo> segments;
    // Transient in-memory refresh/connect activity (e.g. "Reading web page").
    // When set it replaces the derived status text in the progress window.
    std::string phase_text;
    // "Options on completion" tab. show_dialog is already resolved by the
    // caller (-1 inherit is folded into the global setting there); the tab
    // only edits the per-job override afterwards.
    std::string save_path;
    bool show_dialog = true;
    bool exit_app = false;
    completion_actions::PowerAction power =
        completion_actions::PowerAction::none;
    bool force = false;
    std::string open_file;
    bool sleep_available = true;
    bool hibernate_available = true;
};

struct SegmentSpan {
    int x0 = 0;
    int x1 = 0;
    std::string status;
};

// app/progress.py segment_spans verbatim: sorted by start, clamped to
// [0, total], x rounded half-even (Python round), kept only when the
// span is wider than its start.
inline std::vector<SegmentSpan> segment_spans_for(
        const std::vector<ProgressSegmentInfo>& segments, std::int64_t total,
        int width) {
    std::vector<SegmentSpan> out;
    if (total <= 0 || width <= 0) return out;
    std::vector<ProgressSegmentInfo> sorted = segments;
    std::stable_sort(sorted.begin(), sorted.end(),
                     [](const ProgressSegmentInfo& a,
                        const ProgressSegmentInfo& b) {
                         return a.start < b.start;
                     });
    for (const ProgressSegmentInfo& seg : sorted) {
        std::int64_t start = std::max<std::int64_t>(
            0, std::min(total, seg.start));
        std::int64_t current = std::max(start, std::min(total, seg.current));
        if (current > start) {
            int x0 = static_cast<int>(
                std::nearbyint(static_cast<double>(start) *
                               static_cast<double>(width) /
                               static_cast<double>(total)));
            int x1 = static_cast<int>(
                std::nearbyint(static_cast<double>(current) *
                               static_cast<double>(width) /
                               static_cast<double>(total)));
            if (x1 > x0) out.push_back({x0, x1, seg.status});
        }
    }
    return out;
}

struct ProgressSlotRow {
    std::int64_t amount = 0;
    std::string info;
};

// The three progress-tab buttons (main.py:792,861-867). The live tab
// itself ("Download status") shows no extra text; the other two show
// these exact Python info-box bodies.
inline std::string progress_tab_message(const std::string& tab_name) {
    if (tab_name == "Speed Limiter")
        return "Use the Speed limit field in Add URL / Settings.";
    if (tab_name == "Options on completion")
        return "No post-download action is configured.";
    return "";
}

inline const std::array<const char*, 3>& progress_tab_names() {
    static const std::array<const char*, 3> names = {
        "Download status", "Speed Limiter", "Options on completion"};
    return names;
}

// IDM-style transfer rate: one KB is 1024 bytes, shown with three decimals
// ("75.707 KB/sec"). Below 1 KiB/s the byte count is shown instead
// ("512 B/sec"), because KB would round to 0.000; 0 renders as "0 B/sec".
inline std::string format_idm_rate(double bytes_per_second) {
    char buffer[64];
    if (bytes_per_second < 1024.0)
        std::snprintf(buffer, sizeof(buffer), "%.0f B/sec",
                      bytes_per_second < 0 ? 0.0 : bytes_per_second);
    else
        std::snprintf(buffer, sizeof(buffer), "%.3f KB/sec",
                      bytes_per_second / 1024.0);
    return buffer;
}

// "Maximum download speed" edit text: KB/s. Empty, malformed, negative or
// zero text yields 0, which the caller treats as "refuse to enable the
// limiter" (IDM silently ignores it too).
inline double parse_kbps_text(const std::string& text) {
    const char* begin = text.c_str();
    char* end = nullptr;
    double value = std::strtod(begin, &end);
    if (end == begin || value <= 0.0) return 0.0;
    while (*end == ' ' || *end == '\t') ++end;
    if (*end != '\0') return 0.0;  // trailing garbage -> invalid
    return value * 1024.0;
}

// Edit-field text for a stored byte limit: KB/s with up to three decimals
// ("1500", "75.707"); 0 (unlimited) clears the field.
inline std::string format_kbps_text(double bytes_per_second) {
    if (bytes_per_second <= 0) return "";
    char buffer[64];
    std::snprintf(buffer, sizeof(buffer), "%g", bytes_per_second / 1024.0);
    return buffer;
}

// Stateful presenter: holds the last rate/ETA and the ConnectionSlots
// state across ticks, exactly like the Tk dialog's instance fields
// (main.py:782-788). apply() is the pure core of update_from() +
// _update_segments(); the Win32 refresh only writes changed texts.
struct ProgressPresenter {
    std::string last_rate;
    std::string last_eta;
    bool details = true;

    struct Slot {
        std::optional<std::int64_t> index;
        std::int64_t carried = 0;
        std::int64_t bytes = 0;
        std::string status = "idle";
    };
    std::vector<Slot> slots;
    std::map<std::int64_t, int> assigned;  // segment index -> slot id
    std::set<std::int64_t> consumed;
    int slot_count = 0;
    std::string last_signature;

    // app/progress.py ConnectionSlots.update verbatim semantics.
    std::vector<std::pair<std::int64_t, std::string>> update_slots(
            const std::vector<ProgressSegmentInfo>& segments) {
        std::map<std::int64_t, const ProgressSegmentInfo*> by_index;
        for (const ProgressSegmentInfo& s : segments) by_index[s.index] = &s;
        for (auto it = assigned.begin(); it != assigned.end();) {
            if (!by_index.count(it->first)) {
                Slot& slot = slots[static_cast<size_t>(it->second)];
                slot.carried += slot.bytes;
                slot.index.reset();
                slot.bytes = 0;
                slot.status = "idle";
                it = assigned.erase(it);
            } else {
                ++it;
            }
        }
        auto priority = [](const std::string& status) {
            if (status == "active") return 0;
            if (status == "done") return 1;
            if (status == "error") return 2;
            if (status == "pending") return 3;
            return 4;
        };
        std::vector<ProgressSegmentInfo> sorted = segments;
        std::stable_sort(sorted.begin(), sorted.end(),
                         [&](const ProgressSegmentInfo& a,
                             const ProgressSegmentInfo& b) {
                             return priority(a.status) < priority(b.status);
                         });
        for (const ProgressSegmentInfo& seg : sorted) {
            auto found = assigned.find(seg.index);
            if (found != assigned.end()) {
                Slot& slot = slots[static_cast<size_t>(found->second)];
                slot.bytes = std::max<std::int64_t>(0, seg.current - seg.start);
                slot.status = seg.status;
                continue;
            }
            if (consumed.count(seg.index)) continue;
            int free_slot = -1;
            for (size_t i = 0; i < slots.size(); ++i)
                if (!slots[i].index) { free_slot = static_cast<int>(i); break; }
            if (free_slot < 0)
                for (size_t i = 0; i < slots.size(); ++i)
                    if (slots[i].status != "active" &&
                        slots[i].status != "pending") {
                        free_slot = static_cast<int>(i);
                        break;
                    }
            if (free_slot < 0) continue;
            Slot& slot = slots[static_cast<size_t>(free_slot)];
            if (slot.index) {
                slot.carried += slot.bytes;
                assigned.erase(*slot.index);
            }
            slot.index = seg.index;
            slot.bytes = std::max<std::int64_t>(0, seg.current - seg.start);
            slot.status = seg.status;
            assigned[seg.index] = free_slot;
            consumed.insert(seg.index);
        }
        std::vector<std::pair<std::int64_t, std::string>> rows;
        for (const Slot& slot : slots)
            rows.push_back({slot.carried + slot.bytes, slot.status});
        return rows;
    }

    bool toggle_details() {
        details = !details;
        return details;
    }
};

struct ProgressView {
    std::string title;
    std::string url;
    std::string status_text;
    std::string size_text;
    std::string downloaded_text;
    std::string rate_text;
    // Speed Limiter tab: live rate in IDM notation, limiter checkbox state
    // and the KB/s edit text derived from the stored byte limit.
    std::string speed_rate_text;
    bool speed_limiter_checked = false;
    std::string speed_limit_text;
    // "Options on completion" tab.
    std::string save_path_text;
    bool show_dialog_checked = true;
    bool exit_app_checked = false;
    completion_actions::PowerAction power_action =
        completion_actions::PowerAction::none;
    bool force_checked = false;
    std::string completion_open_file;
    std::string eta_text;
    std::string resume_text;
    double pct_value = 0.0;  // 0..100 scale, as the Tk bar maximum=100
    std::string pause_button_text;
    bool pause_enabled = false;
    std::string threads_label;
    std::vector<ProgressSlotRow> slot_rows;
    std::vector<SegmentSpan> spans;
    bool finished = false;  // status == "completed" (main.py:962-966)
    bool changed = true;    // signature differs from the previous apply()
    std::string signature;
};

inline ProgressView build_progress_view(ProgressPresenter& presenter,
                                        const ProgressSnapshot& data,
                                        int segment_width = 700) {
    static const std::string kEmDash = "\xE2\x80\x94";
    double pct_value = data.progress * 100.0;
    char pct_buf[32];
    std::snprintf(pct_buf, sizeof(pct_buf), "%.2f%%", pct_value);
    std::string pct(pct_buf);
    ProgressView v;
    v.title = pct + " " + data.filename;  // main.py:919
    v.url = data.url;
    // Status text (main.py:923-931).
    if (data.status == "queued") v.status_text = "Queued...";
    else if (data.status == "downloading") v.status_text = "Receiving data... (" + pct + ")";
    else if (data.status == "completed") v.status_text = "Complete";
    else if (data.status == "error") v.status_text = "Error";
    else if (data.status == "canceled") v.status_text = "Canceled";
    else if (data.status == "paused") v.status_text = pct;
    else v.status_text = data.status;
    if (!data.phase_text.empty()) v.status_text = data.phase_text;
    v.size_text = data.size ? format_size_display(data.size) : kEmDash;
    v.downloaded_text = format_size_display(data.downloaded) + "  (" + pct + ")";
    // Held rate/ETA (main.py:935-947).
    if (data.speed > 0 || (data.status != "downloading" && data.status != "paused"))
        presenter.last_rate = data.speed > 0 ? format_speed_display(data.speed) : kEmDash;
    v.rate_text = presenter.last_rate.empty() ? kEmDash : presenter.last_rate;
    // Speed Limiter tab (IDM reference): live rate plus the persisted limit.
    v.speed_rate_text = format_idm_rate(data.speed);
    v.speed_limiter_checked = data.speed_limit_bytes > 0;
    v.speed_limit_text = format_kbps_text(data.speed_limit_bytes);
    // "Options on completion" tab.
    v.save_path_text = data.save_path;
    v.show_dialog_checked = data.show_dialog;
    v.exit_app_checked = data.exit_app;
    v.power_action = data.power;
    v.force_checked = data.force;
    v.completion_open_file = data.open_file;
    if (data.status == "downloading") {
        std::string candidate = format_eta_display(data.eta);
        if (!candidate.empty() && candidate != "0 sec")
            presenter.last_eta = candidate;
        v.eta_text = presenter.last_eta.empty() ? std::string("0 sec") : presenter.last_eta;
    } else if (data.status == "paused") {
        v.eta_text = presenter.last_eta;
    } else {
        v.eta_text = "";
    }
    v.resume_text = data.ranges ? "Yes" : "No";
    v.pct_value = pct_value;
    v.pause_button_text = data.status == "paused" ? "Start" : "Pause";
    v.pause_enabled = data.status == "paused" || data.status == "downloading";
    if (!data.phase_text.empty() && data.status != "completed") {
        v.pause_button_text = "Pause";
        v.pause_enabled = true;
    }
    int count = std::max(1, data.threads);
    v.threads_label =
        "Start positions and download progress by connections  (" +
        std::to_string(count) + " threads)";
    // Fixed connection slots (main.py:986-989).
    if (presenter.slot_count != count) {
        presenter.slots.assign(static_cast<size_t>(count), ProgressPresenter::Slot{});
        presenter.assigned.clear();
        presenter.consumed.clear();
        presenter.slot_count = count;
    }
    auto slot_values = presenter.update_slots(data.segments);
    for (const auto& row : slot_values) {
        ProgressSlotRow r;
        r.amount = row.first;
        if (data.status == "paused") r.info = "Disconnected";
        else if (row.second == "active") r.info = "Receiving data...";
        else if (row.second == "pending") r.info = "Connecting...";
        else if (row.second == "done") r.info = "Complete";
        else if (row.second == "idle") r.info = "Idle";
        else r.info = "Error";
        v.slot_rows.push_back(std::move(r));
    }
    v.spans = segment_spans_for(data.segments, data.size,
                                std::max(1, segment_width));
    v.finished = data.status == "completed";
    // Dedup signature: the Win32 refresh rewrites a control only when
    // this changes, mirroring _set's write-when-changed (main.py:908-911).
    std::string sig;
    auto add = [&sig](const std::string& s) { sig += s; sig += '\x1f'; };
    add(v.title); add(v.url); add(v.status_text); add(v.size_text);
    add(v.downloaded_text); add(v.rate_text); add(v.eta_text);
    add(v.speed_rate_text);
    add(v.speed_limiter_checked ? "1" : "0"); add(v.speed_limit_text);
    add(v.save_path_text); add(v.show_dialog_checked ? "1" : "0");
    add(v.exit_app_checked ? "1" : "0");
    add(std::to_string(static_cast<int>(v.power_action)));
    add(v.force_checked ? "1" : "0"); add(v.completion_open_file);
    add(v.resume_text); add(v.pause_button_text);
    add(v.pause_enabled ? "1" : "0"); add(v.threads_label);
    for (const ProgressSlotRow& r : v.slot_rows) {
        add(std::to_string(r.amount));
        add(r.info);
    }
    for (const SegmentSpan& s : v.spans) {
        add(std::to_string(s.x0) + ":" + std::to_string(s.x1) + ":" + s.status);
    }
    add(presenter.details ? "1" : "0");
    v.signature = sig;
    v.changed = sig != presenter.last_signature;
    presenter.last_signature = sig;
    return v;
}

// Window sizes from toggle_details (main.py:879-883), before the
// caller's DPI scale (_px) is applied by main.cpp.
inline std::pair<int, int> progress_window_size(bool details_visible) {
    return details_visible ? std::pair<int, int>{720, 520}
                           : std::pair<int, int>{540, 300};
}

struct ProgressDialogInput {
    std::string task_id;
    ProgressSnapshot initial;
    bool details_visible = true;
    // Button seams (main.py:886-906). toggle_pause_callback mirrors
    // toggle_pause (paused -> resume/"Pause", else pause/"Start";
    // completed tasks are ignored by the caller). cancel_callback
    // mirrors cancel: the caller pauses a queued/downloading task; the
    // header then hides the window. Either may be null (button is a
    // no-op beyond the label/hide behaviour documented above).
    void* callback_context = nullptr;
    void (*toggle_pause_callback)(void* ctx, const std::string& task_id) = nullptr;
    void (*cancel_callback)(void* ctx, const std::string& task_id) = nullptr;
    // Tab info boxes (main.py:861-867): the caller shows the modal info
    // dialog; null keeps the inline tab_message text (header contract:
    // no MessageBox in this header).
    void (*info_callback)(void* ctx, const std::string& title,
                          const std::string& body) = nullptr;
    // Speed Limiter tab: applies a per-job limit (bytes/s, 0 = unlimited).
    // null keeps the checkbox/edit local-only. The "Remember Speed Limiter
    // settings" state lives on ProgressWindow and is read back by the caller
    // through progress_remember_limit() when the user pauses/cancels, so the
    // stored limit can be cleared there.
    void (*set_speed_limit_callback)(void* ctx, const std::string& task_id,
                                     double bytes_per_second,
                                     bool remember) = nullptr;
    // "Options on completion" tab: persists the composed per-job action.
    // null keeps the controls local-only.
    void (*set_completion_callback)(
        void* ctx, const std::string& task_id,
        const completion_actions::CompletionOptions&) = nullptr;
    // Probed once by the caller at startup. Unavailable power actions stay
    // listed with a " (not available)" suffix and map to none when applied.
    bool sleep_available = true;
    bool hibernate_available = true;
};

struct ProgressWindow {
    HWND hwnd = nullptr;
    bool visible = false;
    ProgressPresenter presenter;
    ProgressDialogInput input;
    ProgressView last_view;
    int span_width = 1;
    HWND labels[6]{};
    HWND url_edit = nullptr;
    HWND status_value = nullptr, size_value = nullptr, done_value = nullptr;
    HWND rate_value = nullptr, eta_value = nullptr, resume_value = nullptr;
    HWND bar = nullptr;
    HWND details_button = nullptr, pause_button = nullptr;
    HWND threads_label = nullptr, segment_bar = nullptr, slot_list = nullptr;
    HWND tab_strip = nullptr, tab_message = nullptr;
    // Speed Limiter tab panel (inside the same info frame as the grid).
    HWND speed_rate_label = nullptr, speed_rate_value = nullptr;
    HWND speed_use_check = nullptr, speed_max_label = nullptr;
    HWND speed_limit_edit = nullptr, speed_unit_label = nullptr;
    HWND speed_remember_check = nullptr, speed_hide_button = nullptr;
    bool speed_tab_removed = false;  // "Hide tab"; session-only
    bool speed_panel_visible = false;
    bool remember_limit = true;     // "Remember ..." checkbox state
    // "Options on completion" tab panel.
    HWND options_save_label = nullptr, options_save_edit = nullptr;
    HWND options_show_check = nullptr, options_show_hint = nullptr;
    HWND options_divider = nullptr, options_hint = nullptr;
    HWND options_exit_check = nullptr, options_power_check = nullptr;
    HWND options_power_combo = nullptr, options_force_check = nullptr;
    HWND options_hide_button = nullptr;
    bool options_tab_removed = false;   // "Hide tab"; session-only
    std::wstring completion_open_file;  // preserved across other edits
    RECT info_frame{};  // 1px EDGE box around the URL + metadata grid
    std::vector<HWND> detail_controls;
};

// main.cpp's pause/cancel seams read the window's "Remember Speed Limiter
// settings" state: when it is unchecked, stopping the job clears the stored
// per-job limit.
inline bool progress_remember_limit(const ProgressWindow* window) {
    return !window || window->remember_limit;
}

// ---------------------------------------------------------------------------
// 4. Columns dialog (app/dialogs.py:1371-1452)
// ---------------------------------------------------------------------------

struct ColumnEntry {
    std::string name;     // "size", "status", ...
    std::string heading;  // HEADINGS[name][0]
    bool visible = true;
    int width = 100;
};

// COLUMNS[1:] (main.py:66) with HEADINGS texts/default widths
// (main.py:67-72), all visible -- the dialog's default entry set.
inline std::vector<ColumnEntry> default_column_entries() {
    return {
        {"name", "File Name", true, 210},   {"size", "Size", true, 65},
        {"status", "Status", true, 60},     {"eta", "Time left", true, 60},
        {"rate", "Transfer rate", true, 75},
        {"date", "Last Try Date", true, 80},
        {"desc", "Description", true, 180},
    };
}

inline std::vector<ColumnEntry> make_column_entries(
        const std::vector<std::string>& columns,
        const std::map<std::string, std::string>& headings,
        const std::map<std::string, int>& widths,
        const std::vector<std::string>& visible) {
    std::vector<ColumnEntry> out;
    for (const std::string& name : columns) {
        auto hit = headings.find(name);
        auto wit = widths.find(name);
        ColumnEntry e;
        e.name = name;
        e.heading = hit == headings.end() ? name : hit->second;
        e.visible = std::find(visible.begin(), visible.end(), name) != visible.end();
        e.width = wit == widths.end() ? 100 : wit->second;
        out.push_back(std::move(e));
    }
    return out;
}

// dialogs.py:1403-1405: f" {mark}  {heading:<18} {width}px".
inline std::string column_label(const ColumnEntry& entry) {
    std::string heading = entry.heading;
    if (heading.size() < 18) heading.append(18 - heading.size(), ' ');
    // Python writes a leading space, the mark (or a space), two spaces.
    std::string out = entry.visible ? std::string(" \xE2\x9C\x93  ")
                                    : std::string("    ");
    out += heading + " " + std::to_string(entry.width) + "px";
    return out;
}

inline bool toggle_column_entry(std::vector<ColumnEntry>& entries, int index) {
    if (index < 0 || static_cast<size_t>(index) >= entries.size()) return false;
    entries[static_cast<size_t>(index)].visible =
        !entries[static_cast<size_t>(index)].visible;
    return true;
}

// Returns the new index, or -1 when Python's _move would do nothing
// (no selection, or the target is out of range; dialogs.py:1424-1433).
inline int move_column_entry(std::vector<ColumnEntry>& entries, int index,
                             int offset) {
    int target = index + offset;
    if (index < 0 || target < 0 ||
        static_cast<size_t>(index) >= entries.size() ||
        static_cast<size_t>(target) >= entries.size())
        return -1;
    std::swap(entries[static_cast<size_t>(index)],
              entries[static_cast<size_t>(target)]);
    return target;
}

// dialogs.py:1435-1444: max(35, int(text)); non-numeric text is a no-op.
inline bool set_column_width(std::vector<ColumnEntry>& entries, int index,
                             const std::string& width_text) {
    if (index < 0 || static_cast<size_t>(index) >= entries.size()) return false;
    std::int64_t width = 0;
    if (!parse_int_text(width_text, width)) return false;
    entries[static_cast<size_t>(index)].width =
        static_cast<int>(std::max<std::int64_t>(35, width));
    return true;
}

struct ColumnsDialogInput {
    std::vector<ColumnEntry> entries;
};

struct ColumnsDialogResult {
    bool accepted = false;
    std::vector<std::string> visible_order;  // entry order, shown only
    std::vector<std::string> full_order;     // every entry, entry order
    std::map<std::string, int> widths;
    std::vector<ColumnEntry> entries;
};

// ColumnsDialog._ok (dialogs.py:1446-1451) plus the full_order side
// channel main.py:3658 reads.
inline ColumnsDialogResult collect_columns(
        const std::vector<ColumnEntry>& entries) {
    ColumnsDialogResult r;
    r.accepted = true;
    r.entries = entries;
    for (const ColumnEntry& e : entries) {
        r.full_order.push_back(e.name);
        if (e.visible) r.visible_order.push_back(e.name);
        r.widths[e.name] = e.width;
    }
    return r;
}

// ---------------------------------------------------------------------------
// 5. Toolbar customization (app/dialogs.py:1455-1514; sizes main.py:1913)
// ---------------------------------------------------------------------------

struct ToolbarEntry {
    std::string label;
    bool visible = true;
};

struct ToolbarSizeChoice {
    const char* label;
    double scale;
};

// View > Toolbar submenu labels/factors in menu order (main.py:1914-1916).
inline const std::array<ToolbarSizeChoice, 3>& toolbar_size_choices() {
    static const std::array<ToolbarSizeChoice, 3> choices = {{
        {"Large Buttons", 1.15}, {"Small Buttons", 0.85}, {"Default size", 1.0}}};
    return choices;
}

inline double toolbar_scale_for_choice(const std::string& label) {
    for (const ToolbarSizeChoice& c : toolbar_size_choices())
        if (label == c.label) return c.scale;
    return 1.0;  // "Default size" semantics for unknown labels
}

inline int toolbar_size_choice_index(double scale) {
    const auto& choices = toolbar_size_choices();
    for (size_t i = 0; i < choices.size(); ++i)
        if (std::fabs(choices[i].scale - scale) < 1e-9) return static_cast<int>(i);
    return 2;  // Default size
}

struct ToolbarLayout {
    std::vector<std::string> order;
    std::vector<std::string> visible;
};

// App._toolbar_layout (main.py:1640-1649) verbatim.
inline ToolbarLayout toolbar_layout_from_config(
        const std::vector<std::string>& all_labels,
        const std::vector<std::string>& configured_order,
        const std::vector<std::string>& configured_visible) {
    ToolbarLayout layout;
    for (const std::string& label : configured_order)
        if (std::find(all_labels.begin(), all_labels.end(), label) !=
            all_labels.end())
            layout.order.push_back(label);
    for (const std::string& label : all_labels)
        if (std::find(layout.order.begin(), layout.order.end(), label) ==
            layout.order.end())
            layout.order.push_back(label);
    for (const std::string& label : configured_visible)
        if (std::find(layout.order.begin(), layout.order.end(), label) !=
            layout.order.end())
            layout.visible.push_back(label);
    if (layout.visible.empty()) layout.visible = layout.order;
    return layout;
}

inline std::vector<ToolbarEntry> make_toolbar_entries(
        const std::vector<std::string>& order,
        const std::vector<std::string>& visible) {
    // ToolbarDialog.__init__: shown = set(visible or labels).
    std::vector<std::string> shown = visible.empty() ? order : visible;
    std::vector<ToolbarEntry> out;
    for (const std::string& label : order)
        out.push_back({label, std::find(shown.begin(), shown.end(), label) !=
                                  shown.end()});
    return out;
}

// dialogs.py:1486: f" {'✓' if shown else ' '}  {label}".
inline std::string toolbar_entry_label(const ToolbarEntry& entry) {
    return entry.visible ? std::string(" \xE2\x9C\x93  ") + entry.label
                         : std::string("    ") + entry.label;
}

inline bool toggle_toolbar_entry(std::vector<ToolbarEntry>& entries, int index) {
    if (index < 0 || static_cast<size_t>(index) >= entries.size()) return false;
    entries[static_cast<size_t>(index)].visible =
        !entries[static_cast<size_t>(index)].visible;
    return true;
}

inline int move_toolbar_entry(std::vector<ToolbarEntry>& entries, int index,
                              int offset) {
    int target = index + offset;
    if (index < 0 || target < 0 ||
        static_cast<size_t>(index) >= entries.size() ||
        static_cast<size_t>(target) >= entries.size())
        return -1;
    std::swap(entries[static_cast<size_t>(index)],
              entries[static_cast<size_t>(target)]);
    return target;
}

struct ToolbarDialogInput {
    std::vector<ToolbarEntry> entries;
    double toolbar_scale = 1.0;
};

struct ToolbarDialogResult {
    bool accepted = false;
    std::vector<std::string> shown;       // visible, entry order
    std::vector<std::string> full_order;  // every entry, entry order
    std::vector<ToolbarEntry> entries;
    double toolbar_scale = 1.0;
};

// ToolbarDialog._ok (dialogs.py:1511-1513): ([shown], [full order]).
inline ToolbarDialogResult collect_toolbar(
        const std::vector<ToolbarEntry>& entries, double toolbar_scale = 1.0) {
    ToolbarDialogResult r;
    r.accepted = true;
    r.entries = entries;
    r.toolbar_scale = toolbar_scale;
    for (const ToolbarEntry& e : entries) {
        r.full_order.push_back(e.label);
        if (e.visible) r.shown.push_back(e.label);
    }
    return r;
}

// ---------------------------------------------------------------------------
// 6. Category editor (app/dialogs.py:1553-1583, app/main.py:3701-3721)
// ---------------------------------------------------------------------------

struct CategoryDialogInput {
    std::string name;
    std::string extensions;
    std::string folder;
};

struct CategoryDialogResult {
    bool accepted = false;   // storable: name non-empty after strip
    std::string name;
    std::string extensions;
    std::string folder;
    std::string error;  // always "" -- see below
};

// CategoryDialog._ok strips all three fields; manage_categories then
// silently returns when the name is empty (main.py:3716-3717) -- Python
// shows NO message for this, so `error` stays empty and an empty name
// simply yields accepted=false (the caller stores nothing, exactly like
// Python). Extensions/folder emptiness is not validated in Python
// either: an empty folder routes by the category name via safe_folder
// in _apply_categories, and empty extensions disable extension routing
// for that rule. The native router (ui_parity::validate_categories_json
// / category_parity.h) applies those rules downstream unchanged.
inline bool collect_category(const CategoryDialogInput& in,
                             CategoryDialogResult& out) {
    out = CategoryDialogResult{};
    out.name = trim_text(in.name);
    out.extensions = trim_text(in.extensions);
    out.folder = trim_text(in.folder);
    out.accepted = !out.name.empty();
    return out.accepted;
}

// _category_names fallback (main.py:1225-1226) when no custom categories
// exist.
inline const std::array<const char*, 5>& default_category_names() {
    static const std::array<const char*, 5> names = {
        "Compressed", "Documents", "Music", "Programs", "Video"};
    return names;
}

// The manage_categories pick prompt text (main.py:3703-3705).
inline std::string category_pick_prompt(const std::vector<std::string>& names) {
    return "Edit which category? Current: " + join_strings(names, ", ");
}

// Existing-entry lookup for the editor (main.py:3708-3712): a missing
// entry edits extensions="" and folder=<name>. `custom` maps category
// name -> {extensions, folder} pairs as stored by Python.
inline CategoryDialogInput category_input_for(
        const std::string& name,
        const std::map<std::string, std::pair<std::string, std::string>>& custom) {
    auto found = custom.find(name);
    if (found == custom.end()) return CategoryDialogInput{name, "", name};
    return CategoryDialogInput{name, found->second.first, found->second.second};
}

// ---------------------------------------------------------------------------
// 7. Drop target (app/dialogs.py:1803-1826, app/main.py:3519-3537)
// ---------------------------------------------------------------------------

// Plain model behind the modeless topmost window: open/visible state,
// the text currently in the box, and the urls submitted by Add.
struct DropTargetModel {
    bool open = false;
    bool visible = false;
    std::string text;
    std::vector<std::string> submitted_urls;
    bool submitted = false;
};

inline void drop_target_open_model(DropTargetModel& model,
                                   const std::string& initial_text = "") {
    model.open = true;
    model.visible = true;
    model.submitted = false;
    model.submitted_urls.clear();
    if (!initial_text.empty()) model.text = initial_text;
}

inline void drop_target_hide_model(DropTargetModel& model) {
    model.visible = false;
}

// _collect_drop_target: closing without Add yields no urls; Add parses
// the text box with the http(s) line filter (dialogs.py:1823-1826).
inline std::vector<std::string> drop_target_submit_model(
        DropTargetModel& model, const std::string& text) {
    model.text = text;
    model.submitted_urls = parse_url_lines(text);
    model.submitted = true;
    model.open = false;
    model.visible = false;
    return model.submitted_urls;
}

inline void drop_target_discard_model(DropTargetModel& model) {
    model.submitted_urls.clear();
    model.submitted = false;
    model.open = false;
    model.visible = false;
}

struct DropTargetInput {
    std::string initial_text;
};

struct DropTargetWindow {
    HWND hwnd = nullptr;
    DropTargetModel model;
};

// ---------------------------------------------------------------------------
// 8. Export / import pure formats (app/main.py:3438-3497)
// ---------------------------------------------------------------------------

struct ExportJob {
    std::string url;
    std::string filename;
    std::string dest_dir;
    std::string category;
    std::string description;
    std::string source_url;
    std::string queue;
};

// export_jobs text branch (main.py:3449-3451): one
// url<TAB>filename<TAB>category<TAB>description line per task. Fields
// are written raw, exactly like Python (a tab/newline inside a field
// corrupts the line on re-import -- preserved deliberately).
inline std::string export_jobs_text(const std::vector<ExportJob>& jobs) {
    std::string out;
    for (const ExportJob& job : jobs) {
        out += job.url + "\t" + job.filename + "\t" + job.category + "\t" +
               job.description + "\n";
    }
    return out;
}

// export_jobs JSON branch (main.py:3453-3456): json.dump(..., indent=2)
// of objects with keys URL/FILENAME/DEST_DIR/CATEGORY/DESCRIPTION/
// SOURCE_URL/QUEUE in that order. Non-ASCII is emitted as UTF-8 here
// (Python's json.dump escapes it as \uXXXX by default); both forms read
// identically through import_jobs_text_json below.
inline std::string export_jobs_json(const std::vector<ExportJob>& jobs) {
    if (jobs.empty()) return "[]";
    std::string out = "[\n";
    for (size_t i = 0; i < jobs.size(); ++i) {
        const ExportJob& job = jobs[i];
        out += "  {\n";
        out += "    \"url\": " + json_quote(job.url) + ",\n";
        out += "    \"filename\": " + json_quote(job.filename) + ",\n";
        out += "    \"dest_dir\": " + json_quote(job.dest_dir) + ",\n";
        out += "    \"category\": " + json_quote(job.category) + ",\n";
        out += "    \"description\": " + json_quote(job.description) + ",\n";
        out += "    \"source_url\": " + json_quote(job.source_url) + ",\n";
        out += "    \"queue\": " + json_quote(job.queue) + "\n";
        out += i + 1 < jobs.size() ? "  },\n" : "  }\n";
    }
    out += "]";
    return out;
}

struct ImportEntry {
    std::string url;
    std::string filename;
    std::string dest_dir;
    std::string category;
    bool category_present = false;
    std::string description;
    std::string source_url;
    std::string queue;
};

struct ImportResult {
    std::vector<ImportEntry> entries;
    int skipped = 0;      // non-empty lines/items that were not kept
    int total = 0;        // non-empty lines/items examined
    std::string error;    // whole-file failure only (malformed JSON)
};

// import_jobs text branch (main.py:3469-3473): only the first
// tab-separated field of each line is read, stripped, and kept when it
// starts http(s)://. Blank lines are ignored entirely (not counted);
// every other rejected line increments `skipped`.
inline ImportResult import_jobs_text(const std::string& text) {
    ImportResult r;
    for (const std::string& line : split_lines(text)) {
        if (trim_text(line).empty()) continue;
        ++r.total;
        std::string url = trim_text(line.substr(0, line.find('\t')));
        if (line_is_http_url(url)) {
            ImportEntry e;
            e.url = url;
            r.entries.push_back(std::move(e));
        } else {
            ++r.skipped;
        }
    }
    return r;
}

// import_jobs JSON branch (main.py:3474-3477), tolerant variant: items
// that are not objects, or whose url (when a string) does not start
// http(s)://, are skipped and counted instead of aborting the import.
// A document that is not a JSON array at all still fails whole with
// `error` set, mirroring Python's ValueError path (3478-3480).
inline ImportResult import_jobs_json(const std::string& text) {
    ImportResult r;
    Json root;
    if (!JsonParser(text).parse(root) || root.type != Json::Type::array) {
        r.error = "import file is not a MyDM JSON array";
        return r;
    }
    for (const Json& item : root.items) {
        ++r.total;
        if (item.type != Json::Type::object) {
            ++r.skipped;
            continue;
        }
        ImportEntry e;
        e.url = item.string("url");
        e.filename = item.string("filename");
        e.dest_dir = item.string("dest_dir");
        e.description = item.string("description");
        e.source_url = item.string("source_url");
        e.queue = item.string("queue");
        const Json* category = item.get("category");
        e.category_present = category != nullptr &&
                             category->type == Json::Type::string;
        e.category = item.string("category");
        if (!line_is_http_url(trim_text(e.url))) {
            ++r.skipped;
            continue;
        }
        e.url = trim_text(e.url);
        r.entries.push_back(std::move(e));
    }
    return r;
}

// The per-item resolution of import_jobs (main.py:3482-3496) without the
// duplicate check / engine add, which stay caller-side: filename falls
// back to filename_from_url, category defaults to "General" only when
// the key is absent, queue to "Default" when empty. An empty dest_dir
// stays empty -- Python calls engine.destination_for(name, category,
// url) there, and the caller must do the same (ui_parity or Store).
struct ResolvedImportEntry {
    std::string url;
    std::string filename;
    std::string dest_dir;
    std::string category;
    std::string queue;
    std::string source_url;
    std::string description;
};

inline ResolvedImportEntry resolve_import_entry(const ImportEntry& entry) {
    ResolvedImportEntry r;
    r.url = entry.url;
    r.filename = entry.filename.empty()
                     ? ui_parity::filename_from_url(entry.url)
                     : entry.filename;
    r.dest_dir = entry.dest_dir;
    r.category = entry.category_present ? entry.category
                                        : std::string("General");
    r.queue = entry.queue.empty() ? std::string("Default") : entry.queue;
    r.source_url = entry.source_url;
    r.description = entry.description;
    return r;
}

// main.py:3497 status line.
inline std::string import_status_text(int added) {
    return "Imported " + std::to_string(added) + " download(s)";
}

// ---------------------------------------------------------------------------
// 9. Help topics (app/main.py:3832-3865, 3939-3952)
// ---------------------------------------------------------------------------

enum class HelpTopicId {
    help_contents,
    tutorials,
    scheduler_queues,
    grabber_help,
    tip_of_day,
    home_page,
    contact_support,
    about,
    tell_a_friend,
};

struct HelpTopic {
    HelpTopicId id = HelpTopicId::help_contents;
    std::string title;
    std::string body;
};

// app/version.py:15-16 constants, used by the default About body.
inline const char* kAppVersion = "1.0.2";
inline const char* kAppChannel = "beta";

// about() (main.py:3944-3952) with caller-supplied facts: ipc_display is
// ipc.address when the IPC server is up, else the literal "offline".
inline HelpTopic make_about_topic(const std::string& version,
                                  const std::string& channel,
                                  const std::string& ipc_display,
                                  const std::string& download_dir) {
    HelpTopic topic;
    topic.id = HelpTopicId::about;
    topic.title = "MyDM";
    topic.body = std::string("MyDM\n\n") +
                 "IDM-style segmented downloader with browser capture, "
                 "streaming-video detection and automatic expired-link "
                 "refresh.\n\n" +
                 "Version: " + version + " (" + channel + ")\n" +
                 "IPC: " + ipc_display + "\n" +
                 "Downloads: " + download_dir;
    return topic;
}

// Exact Python titles/bodies. Tutorials aliases Help contents
// (main.py:3839-3840) and Contact Support aliases Home Page
// (3864-3865); homepage() title is "MyDM", not "MyDM Home Page".
inline HelpTopic help_topic(HelpTopicId id) {
    HelpTopic topic;
    topic.id = id;
    switch (id) {
        case HelpTopicId::help_contents:
        case HelpTopicId::tutorials:
            topic.title = "MyDM Help";
            topic.body =
                "Add URLs with Tasks \xE2\x86\x92 Add new download, or let the browser\n"
                "extension capture links. Double-click a row for properties.\n"
                "Full documentation: README.md in the MyDM folder.";
            break;
        case HelpTopicId::scheduler_queues:
            topic.title = "Scheduler and queues";
            topic.body =
                "Scheduler sets a start time for the selected download.\n"
                "Queues can be created and limited in Downloads \xE2\x86\x92 Options.";
            break;
        case HelpTopicId::grabber_help:
            topic.title = "Site grabber";
            topic.body =
                "Enter a page URL and scan for downloadable links, then\n"
                "select the ones to add. Scans are limited to one page.";
            break;
        case HelpTopicId::tip_of_day:
            topic.title = "Tip of the Day";
            topic.body =
                "Right-click column headings to resize columns; the list\n"
                "scrolls horizontally when they no longer fit.";
            break;
        case HelpTopicId::home_page:
        case HelpTopicId::contact_support:
            topic.title = "MyDM";
            topic.body = "MyDM is a local project; see README.md for details.";
            break;
        case HelpTopicId::tell_a_friend:
            topic.title = "Tell a Friend";
            topic.body =
                "MyDM \xE2\x80\x94 an IDM-style download manager with segmented "
                "downloads and browser capture.";
            break;
        case HelpTopicId::about:
            return make_about_topic(kAppVersion, kAppChannel, "offline", "");
    }
    return topic;
}

// Help-menu order (main.py:1929-1940, skipping Check for updates which
// is not a static text topic).
inline const std::array<HelpTopicId, 9>& help_topic_order() {
    static const std::array<HelpTopicId, 9> order = {
        HelpTopicId::help_contents, HelpTopicId::tutorials,
        HelpTopicId::scheduler_queues, HelpTopicId::grabber_help,
        HelpTopicId::tip_of_day, HelpTopicId::home_page,
        HelpTopicId::contact_support, HelpTopicId::about,
        HelpTopicId::tell_a_friend};
    return order;
}

// ---------------------------------------------------------------------------
// 10. Font chooser (app/dialogs.py:1517-1550)
// ---------------------------------------------------------------------------

struct FontChoiceInput {
    std::string family = "Tahoma";  // main.py:3750 default
    int size = 8;                   // main.py:3751 default
};

struct FontChoiceValues {
    std::string family;
    std::string size_text;
};

struct FontChoiceResult {
    bool accepted = false;
    std::string family = "Tahoma";
    int size = 8;
    std::string error;
};

inline FontChoiceInput normalized_font_input(FontChoiceInput in) {
    if (trim_text(in.family).empty()) in.family = "Tahoma";
    if (in.size < 6 || in.size > 32) in.size = 8;
    return in;
}

// FontDialog._ok (dialogs.py:1540-1549): int size within 6..32, else
// "Enter a size between 6 and 32." and the dialog stays open.
inline bool collect_font(const FontChoiceValues& v, FontChoiceResult& out) {
    out = FontChoiceResult{};
    out.family = v.family;
    std::int64_t size = 0;
    if (!parse_int_text(v.size_text, size) || size < 6 || size > 32) {
        out.error = "Enter a size between 6 and 32.";
        out.size = 8;
        return false;
    }
    out.size = static_cast<int>(size);
    out.accepted = true;
    return true;
}

// CHOOSEFONTW conversions: LOGFONT height is -MulDiv(points, dpi, 72).
inline int font_point_to_logfont_height(int points, int dpi) {
    return -MulDiv(points, dpi, 72);
}

inline int logfont_height_to_point(int height, int dpi) {
    if (dpi <= 0) return 8;
    int magnitude = height < 0 ? -height : height;
    return MulDiv(magnitude, 72, dpi);
}

// ---------------------------------------------------------------------------
// Win32 implementation (custom-window pattern, as in ui_dialogs.h /
// ui_windows.h). Modal dialogs disable the parent and consume WM_QUIT;
// the progress and drop-target windows are modeless and do neither.
// ---------------------------------------------------------------------------

BatchDialogResult show_batch_dialog(HWND parent, const BatchDialogInput& input);
FilePropertiesResult show_file_properties_dialog(
    HWND parent, const FilePropertiesInput& input);
bool show_progress_dialog(HWND parent, ProgressWindow& window,
                          const ProgressDialogInput& input);
bool refresh_progress_window(ProgressWindow& window,
                             const ProgressSnapshot& snapshot);
void close_progress_window(ProgressWindow& window);
ColumnsDialogResult show_columns_dialog(HWND parent,
                                        const ColumnsDialogInput& input);
ToolbarDialogResult show_toolbar_dialog(HWND parent,
                                        const ToolbarDialogInput& input);
CategoryDialogResult show_category_dialog(HWND parent,
                                          const CategoryDialogInput& input);
bool show_drop_target(HWND parent, DropTargetWindow& window,
                      const DropTargetInput& input);
bool show_help_topic(HWND parent, HelpTopicId id);
bool show_help_topic(HWND parent, const HelpTopic& topic);
FontChoiceResult show_font_dialog(HWND parent, const FontChoiceInput& input);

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

inline void centered_position(HWND parent, int width, int height, int& x,
                              int& y) {
    RECT area{};
    if (parent && GetWindowRect(parent, &area)) {
        x = area.left + ((area.right - area.left) - width) / 2;
        y = area.top + ((area.bottom - area.top) - height) / 3;
        return;
    }
    int screen_w = GetSystemMetrics(SM_CXSCREEN);
    int screen_h = GetSystemMetrics(SM_CYSCREEN);
    x = (screen_w - width) / 2;
    y = (screen_h - height) / 3;
}

// Modal loop shared by the modal dialogs, following prompt_number:
// disable the parent, show, pump until WM_QUIT (posted by the dialog's
// WM_DESTROY), then restore the parent and foreground/focus.
inline void run_modal(HWND parent, HWND dialog) {
    if (parent && IsWindow(parent)) EnableWindow(parent, FALSE);
    ui_dialogs::detail::activate_owned_window(dialog);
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
    init.dwSize = sizeof(init);
    init.dwICC = ICC_LISTVIEW_CLASSES | ICC_PROGRESS_CLASS;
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
        SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
    return control;
}

inline HWND add_edit(HWND parent, const std::string& text, DWORD extra,
                     int x, int y, int width, int height, int id, HFONT font) {
    HWND control = CreateWindowExW(
        WS_EX_CLIENTEDGE, L"EDIT", to_wide(text).c_str(),
        WS_CHILD | WS_VISIBLE | WS_TABSTOP | extra, px_for(parent, x),
        px_for(parent, y), px_for(parent, width), px_for(parent, height),
        parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (control && font)
        SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
    return control;
}

inline HWND add_check(HWND parent, const wchar_t* text, int x, int y,
                      int width, bool checked, int id, HFONT font) {
    HWND control = add_control(L"BUTTON", text,
                               WS_TABSTOP | BS_AUTOCHECKBOX, x, y, width, 20,
                               parent, id, font);
    if (control && checked)
        SendMessageW(control, BM_SETCHECK, BST_CHECKED, 0);
    return control;
}

inline bool check_state(HWND control) {
    return control && SendMessageW(control, BM_GETCHECK, 0, 0) == BST_CHECKED;
}

inline HWND add_combo(HWND parent, const std::vector<std::string>& choices,
                      const std::string& current, bool dropdown_list,
                      int x, int y, int width, int id, HFONT font) {
    DWORD style = CBS_DROPDOWN | WS_TABSTOP | WS_VSCROLL;
    if (dropdown_list) style |= CBS_DROPDOWNLIST;
    HWND combo = CreateWindowExW(
        0, L"COMBOBOX", L"", WS_CHILD | WS_VISIBLE | style, px_for(parent, x), px_for(parent, y),
        px_for(parent, width), px_for(parent, 120),
        parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (!combo) return nullptr;
    if (font)
        SendMessageW(combo, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
    for (const std::string& choice : choices)
        SendMessageW(combo, CB_ADDSTRING, 0,
                     reinterpret_cast<LPARAM>(to_wide(choice).c_str()));
    std::wstring text = to_wide(current);
    int found = CB_ERR;
    if (!text.empty())
        found = static_cast<int>(SendMessageW(combo, CB_FINDSTRINGEXACT, 0,
                                              reinterpret_cast<LPARAM>(text.c_str())));
    if (found != CB_ERR)
        SendMessageW(combo, CB_SETCURSEL, static_cast<WPARAM>(found), 0);
    else
        SetWindowTextW(combo, text.c_str());
    return combo;
}

inline std::string combo_text(HWND combo) {
    return edit_text(combo);
}

inline void set_status_text(HWND control, const std::string& text) {
    if (control) SetWindowTextW(control, to_wide(text).c_str());
}

inline HWND add_ok_cancel(HWND parent, int ok_id, int cancel_id, int y,
                          int right_edge, HFONT font,
                          const wchar_t* ok_text = L"OK") {
    add_control(L"BUTTON", L"Cancel", WS_TABSTOP, right_edge - 110, y, 110, 28,
                parent, cancel_id, font);
    return add_control(L"BUTTON", ok_text, WS_TABSTOP | BS_DEFPUSHBUTTON,
                       right_edge - 228, y, 110, 28, parent, ok_id, font);
}

// --- Batch dialog -----------------------------------------------------------

constexpr int kBatchUrls = 6101, kBatchPattern = 6102, kBatchFirst = 6103,
              kBatchLast = 6104, kBatchCategory = 6105, kBatchQueue = 6106,
              kBatchStartNow = 6107, kBatchAdd = 6108, kBatchCancel = 6109,
              kBatchStatus = 6110;

struct BatchState {
    BatchDialogInput input;
    BatchDialogResult result;
    HWND urls = nullptr, pattern = nullptr, first = nullptr, last = nullptr;
    HWND category = nullptr, queue = nullptr, start_now = nullptr;
    HWND status = nullptr;
};

inline BatchValues collect_batch_controls(BatchState* state) {
    BatchValues v;
    v.urls_text = edit_text(state->urls);
    v.pattern = edit_text(state->pattern);
    v.first_text = edit_text(state->first);
    v.last_text = edit_text(state->last);
    v.category = combo_text(state->category);
    v.queue = combo_text(state->queue);
    v.start_now = check_state(state->start_now);
    return v;
}

inline LRESULT CALLBACK batch_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                   LPARAM lparam) {
    auto* state = reinterpret_cast<BatchState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<BatchState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        const BatchDialogInput& in = state->input;
        add_control(L"STATIC", L"URLs (one per line):", SS_LEFT, 14, 12, 300, 20,
                    hwnd, 0, font);
        state->urls = add_edit(hwnd, in.urls_text,
                               ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL, 14, 36,
                               492, 110, kBatchUrls, font);
        add_control(L"STATIC", L"or pattern (# is replaced):", SS_LEFT, 14, 158,
                    220, 20, hwnd, 0, font);
        state->pattern = add_edit(hwnd, in.pattern, 0, 240, 156, 266, 24,
                                  kBatchPattern, font);
        add_control(L"STATIC", L"From:", SS_LEFT, 14, 192, 60, 20, hwnd, 0, font);
        state->first = add_edit(hwnd, in.first_text, 0, 80, 190, 60, 24,
                                kBatchFirst, font);
        add_control(L"STATIC", L"To:", SS_LEFT, 150, 192, 40, 20, hwnd, 0, font);
        state->last = add_edit(hwnd, in.last_text, 0, 195, 190, 60, 24,
                               kBatchLast, font);
        add_control(L"STATIC", L"Category:", SS_LEFT, 14, 228, 90, 20, hwnd, 0,
                    font);
        std::vector<std::string> categories;
        for (const char* c : batch_category_choices()) categories.push_back(c);
        state->category = add_combo(hwnd, categories, in.category, false, 110,
                                    226, 140, kBatchCategory, font);
        add_control(L"STATIC", L"Queue:", SS_LEFT, 270, 228, 60, 20, hwnd, 0,
                    font);
        std::vector<std::string> queues = in.queue_choices;
        if (queues.empty()) queues.push_back(in.queue);
        state->queue = add_combo(hwnd, queues, in.queue, false, 335, 226, 140,
                                 kBatchQueue, font);
        state->start_now = add_check(
            hwnd, L"Start immediately (otherwise add paused)", 14, 262, 400,
            in.start_now, kBatchStartNow, font);
        state->status = add_control(L"STATIC", L"", SS_LEFT, 14, 292, 492, 20,
                                    hwnd, kBatchStatus, font);
        add_ok_cancel(hwnd, kBatchAdd, kBatchCancel, 318, 506, font, L"Add");
        if (state->urls) SetFocus(state->urls);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kBatchAdd || id == IDOK) {
            BatchDialogResult r;
            if (!collect_batch(collect_batch_controls(state), r)) {
                // Python shows this wording in an error box titled
                // "Batch download" (dialogs.py:461-474); this header is
                // MessageBox-free by contract, so the caller-owned dialog
                // keeps the values and shows it inline here.
                set_status_text(state->status, r.error);
                return 0;
            }
            state->result = std::move(r);
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kBatchCancel || id == IDCANCEL) {
            state->result = BatchDialogResult{};
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result = BatchDialogResult{};
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_batch_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = batch_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeBatchDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- File Properties dialog -------------------------------------------------

constexpr int kPropsType = 6201, kPropsStatus = 6202, kPropsSize = 6203,
              kPropsPath = 6204, kPropsMove = 6205, kPropsAddress = 6206,
              kPropsDescription = 6207, kPropsSource = 6208,
              kPropsReferer = 6209, kPropsOpen = 6210, kPropsOk = 6211,
              kPropsLastTry = 6212, kPropsResult = 6213, kPropsDetails = 6214;

struct FilePropertiesState {
    FilePropertiesInput input;
    FilePropertiesResult result;
    HWND path = nullptr, description = nullptr, open_button = nullptr;
};

inline void finish_file_properties(FilePropertiesState* state, HWND hwnd,
                                   bool open_requested) {
    state->result = collect_file_properties(
        state->input, edit_text(state->description), open_requested);
    DestroyWindow(hwnd);
}

inline LRESULT CALLBACK file_properties_proc(HWND hwnd, UINT msg,
                                             WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<FilePropertiesState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<FilePropertiesState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        const FilePropertiesInput& in = state->input;
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        add_control(L"STATIC", to_wide(in.filename).c_str(), SS_NOPREFIX | SS_ENDELLIPSIS,
                    14, 12, 580, 20, hwnd, 0, font);
        auto field = [&](const wchar_t* label, int y, const std::string& value,
                         int id) {
            add_control(L"STATIC", label, SS_LEFT, 14, y + 3, 110, 20, hwnd, 0,
                        font);
            return add_edit(hwnd, value, ES_READONLY | ES_AUTOHSCROLL, 130, y, 464,
                            24, id, font);
        };
        field(L"Type:", 40, file_type_display(in.filename), kPropsType);
        field(L"Status:", 72, capitalize_ascii(in.status), kPropsStatus);
        field(L"Size:", 104, file_size_display(in.total_size), kPropsSize);
        add_control(L"STATIC", L"Save To:", SS_LEFT, 14, 139, 110, 20, hwnd, 0,
                    font);
        state->path = add_edit(hwnd, file_save_to_path(in),
                               ES_READONLY | ES_AUTOHSCROLL, 130,
                               136, 370, 24, kPropsPath, font);
        HWND move_button = add_control(
            L"BUTTON", L"Move", WS_TABSTOP, 508, 136, 86, 24, hwnd, kPropsMove,
            font);
        if (move_button && !file_move_enabled(in.status))
            EnableWindow(move_button, FALSE);
        field(L"Address:", 168, in.url, kPropsAddress);
        add_control(L"STATIC", L"Description:", SS_LEFT, 14, 203, 110, 20, hwnd,
                    0, font);
        state->description = add_edit(hwnd, in.description, 0, 130, 200, 464,
                                      24, kPropsDescription, font);
        add_control(L"STATIC", L"The web page from which this file was obtained:",
                    SS_LEFT, 14, 234, 500, 20, hwnd, 0, font);
        DWORD source_style = SS_NOPREFIX | SS_ENDELLIPSIS;
        if (source_is_link(in.source_url)) source_style |= SS_NOTIFY;
        add_control(L"STATIC",
                    to_wide(source_display_text(in.source_url)).c_str(),
                    source_style, 14, 256, 580, 20, hwnd, kPropsSource, font);
        field(L"Referer:", 284, referer_from_headers(in.headers), kPropsReferer);
        // Bottom summary: Last try, Result, and Details only for errors.
        const FilePropertiesStatusView status_view =
            file_properties_status(in);
        int row_y = 316;
        field(L"Last try:", row_y, status_view.last_try, kPropsLastTry);
        row_y += 32;
        field(L"Result:", row_y, status_view.result, kPropsResult);
        if (status_view.show_details) {
            row_y += 32;
            field(L"Details:", row_y, status_view.details, kPropsDetails);
        }
        const int buttons_y = file_properties_dialog_height(in) - 42;
        state->open_button = add_control(L"BUTTON", L"Open", WS_TABSTOP, 386,
                                         buttons_y, 100, 28, hwnd, kPropsOpen,
                                         font);
        if (state->open_button && !file_open_enabled(in.status))
            EnableWindow(state->open_button, FALSE);
        add_control(L"BUTTON", L"OK", WS_TABSTOP | BS_DEFPUSHBUTTON, 494,
                    buttons_y, 100, 28, hwnd, kPropsOk, font);
        if (state->description) SetFocus(state->description);
        return 0;
    }
    if (msg == WM_CTLCOLORSTATIC) {
        // Render the source-page link as a blue hyperlink, matching its
        // clickable behaviour.
        if (reinterpret_cast<HWND>(lparam) == GetDlgItem(hwnd, kPropsSource) &&
            state->input.open_url_callback &&
            source_is_link(state->input.source_url)) {
            HDC dc = reinterpret_cast<HDC>(wparam);
            SetTextColor(dc, RGB(0, 102, 204));
            SetBkMode(dc, TRANSPARENT);
            // Keep the themed dialog surface behind the link instead of a
            // white system-window box in dark mode.
            auto* theme = reinterpret_cast<native_theme_controls::State*>(
                GetPropW(hwnd, L"MyDMThemeState"));
            if (theme) {
                SetBkColor(dc, theme->colors.bg);
                return reinterpret_cast<LRESULT>(theme->bg);
            }
            return reinterpret_cast<LRESULT>(GetSysColorBrush(COLOR_WINDOW));
        }
    }
    if (msg == WM_SETCURSOR && state->input.open_url_callback &&
        source_is_link(state->input.source_url)) {
        // Hand cursor over the clickable source-page link.
        if (reinterpret_cast<HWND>(wparam) == GetDlgItem(hwnd, kPropsSource)) {
            SetCursor(LoadCursorW(nullptr, MAKEINTRESOURCEW(32649))); // IDC_HAND
            return TRUE;
        }
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (HIWORD(wparam) == STN_CLICKED && id == kPropsSource) {
            if (state->input.open_url_callback && source_is_link(state->input.source_url))
                state->input.open_url_callback(state->input.callback_context,
                                               state->input.source_url);
            return 0;
        }
        if (id == kPropsOpen) {
            finish_file_properties(state, hwnd, true);
            return 0;
        }
        if (id == kPropsOk || id == IDOK) {
            finish_file_properties(state, hwnd, false);
            return 0;
        }
        if (id == kPropsMove) {
            if (state->input.move_callback) {
                std::string new_path = edit_text(state->path);
                if (state->input.move_callback(state->input.callback_context,
                                               new_path)) {
                    state->input.final_path = new_path;
                    SetWindowTextW(state->path, to_wide(new_path).c_str());
                }
            }
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        // Python: WM_DELETE_WINDOW -> _save (main.py:633). No cancel.
        finish_file_properties(state, hwnd, false);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_file_properties_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = file_properties_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeFilePropertiesDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Progress dialog (modeless) ---------------------------------------------

constexpr int kProgTab0 = 6301,
              kProgUrl = 6304, kProgBar = 6305, kProgDetails = 6306,
              kProgPause = 6307, kProgCancel = 6308, kProgSlotList = 6309,
              kProgSegmentBar = 6310, kProgTabMessage = 6311,
              kProgSpeedUse = 6312, kProgSpeedEdit = 6313,
              kProgSpeedRemember = 6314, kProgSpeedHide = 6315,
              kProgOptionsShow = 6316, kProgOptionsExit = 6317,
              kProgOptionsPower = 6318, kProgOptionsCombo = 6319,
              kProgOptionsForce = 6320, kProgOptionsHide = 6321;

inline LRESULT CALLBACK segment_bar_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                         LPARAM lparam) {
    if (msg == WM_ERASEBKGND) return 1;
    if (msg == WM_PAINT) {
        auto* window = reinterpret_cast<ProgressWindow*>(
            GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(hwnd, &paint);
        RECT rect{};
        GetClientRect(hwnd, &rect);
        auto colors = native_theme_controls::palette(
            native_theme_controls::current_dark(hwnd));
        HBRUSH bg = CreateSolidBrush(colors.bg);
        FillRect(dc, &rect, bg);
        DeleteObject(bg);
        RECT inner = rect;
        InflateRect(&inner, -1, -1);
        if (window && inner.right > inner.left && inner.bottom > inner.top) {
            // Each worker slice is a blue two-tone block (lighter top half,
            // darker bottom half) with a 1px red start-position divider.
            const int width = (std::max)(1, int(inner.right - inner.left));
            const int middle = (inner.top + inner.bottom) / 2;
            for (const SegmentSpan& span : window->last_view.spans) {
                int x0 = inner.left + MulDiv(span.x0, width, window->span_width);
                int x1 = inner.left + MulDiv(span.x1, width, window->span_width);
                if (x1 <= x0) x1 = x0 + 1;
                RECT top{x0, inner.top, x1, middle};
                RECT bottom{x0, middle, x1, inner.bottom};
                HBRUSH light = CreateSolidBrush(RGB(0x28, 0x90, 0xe8));
                FillRect(dc, &top, light);
                DeleteObject(light);
                HBRUSH deep = CreateSolidBrush(RGB(0x0d, 0x5c, 0xb0));
                FillRect(dc, &bottom, deep);
                DeleteObject(deep);
                RECT divider{x0, inner.top, x0 + 1, inner.bottom};
                HBRUSH red = CreateSolidBrush(RGB(0xd9, 0x2b, 0x2b));
                FillRect(dc, &divider, red);
                DeleteObject(red);
            }
        }
        if (window) {
            HBRUSH edge = CreateSolidBrush(colors.edge);
            FrameRect(dc, &rect, edge);
            DeleteObject(edge);
        }
        EndPaint(hwnd, &paint);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_segment_bar_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = segment_bar_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeSegmentBar";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// Overall progress: flat blue fill over a crisp track with a 1px EDGE frame,
// replacing the Aero shimmer of the stock progress bar.
inline LRESULT CALLBACK flat_progress_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                          LPARAM lparam, UINT_PTR id,
                                          DWORD_PTR) {
    if (msg == WM_NCDESTROY) {
        RemoveWindowSubclass(hwnd, flat_progress_proc, id);
        return DefSubclassProc(hwnd, msg, wparam, lparam);
    }
    if (msg == WM_ERASEBKGND) return 1;
    if (msg == WM_PAINT) {
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(hwnd, &paint);
        if (!dc) return 0;
        RECT rect{};
        GetClientRect(hwnd, &rect);
        auto colors = native_theme_controls::palette(
            native_theme_controls::current_dark(hwnd));
        HBRUSH track = CreateSolidBrush(RGB(0xe6, 0xe6, 0xe6));
        FillRect(dc, &rect, track);
        DeleteObject(track);
        PBRANGE range{};
        SendMessageW(hwnd, PBM_GETRANGE, FALSE,
                     reinterpret_cast<LPARAM>(&range));
        const int pos = static_cast<int>(
            SendMessageW(hwnd, PBM_GETPOS, 0, 0));
        const int span = range.iHigh - range.iLow;
        int fraction = span > 0 ? pos - range.iLow : 0;
        if (fraction < 0) fraction = 0;
        if (fraction > span) fraction = span;
        RECT fill = rect;
        InflateRect(&fill, -1, -1);
        if (span > 0)
            fill.right = fill.left +
                MulDiv(fill.right - fill.left, fraction, span);
        if (span > 0 && fill.right > fill.left && fill.bottom > fill.top) {
            HBRUSH blue = CreateSolidBrush(RGB(0x23, 0x74, 0xb8));
            FillRect(dc, &fill, blue);
            DeleteObject(blue);
        }
        HBRUSH edge = CreateSolidBrush(colors.edge);
        FrameRect(dc, &rect, edge);
        DeleteObject(edge);
        EndPaint(hwnd, &paint);
        return 0;
    }
    return DefSubclassProc(hwnd, msg, wparam, lparam);
}

// WS_MINIMIZEBOX gives the progress window a minimize button beside close.
constexpr DWORD kProgressStyle = WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS |
                                 WS_SYSMENU | WS_MINIMIZEBOX | WS_THICKFRAME;

// The presenter sizes describe the client. Allow the connections list to
// shrink on smaller monitors, keeping its header and first rows accessible.
inline SIZE progress_outer_size(bool details, int dpi, bool minimum = false) {
    auto size = progress_window_size(details && !minimum);
    if (minimum && details) size.second = 420;
    RECT frame{0, 0, px_at(size.first, dpi), px_at(size.second, dpi)};
    AdjustWindowRectExForDpi(&frame, kProgressStyle, FALSE, 0, dpi);
    return {frame.right - frame.left, frame.bottom - frame.top};
}

inline void progress_resize(HWND hwnd, bool details, int dpi, RECT anchor, SIZE size) {
    const SIZE minimum = progress_outer_size(details, dpi, true);
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    if (GetMonitorInfoW(MonitorFromRect(&anchor, MONITOR_DEFAULTTONEAREST), &monitor)) {
        const RECT& work = monitor.rcWork;
        size.cx = (std::max)(minimum.cx, (std::min)(size.cx, work.right - work.left));
        size.cy = (std::max)(minimum.cy, (std::min)(size.cy, work.bottom - work.top));
        anchor.left = (std::max)(work.left, (std::min)(anchor.left, work.right - size.cx));
        anchor.top = (std::max)(work.top, (std::min)(anchor.top, work.bottom - size.cy));
    }
    SetWindowPos(hwnd, nullptr, anchor.left, anchor.top, size.cx, size.cy,
                 SWP_NOACTIVATE | SWP_NOZORDER);
}

inline void progress_set_dpi(HWND hwnd, int dpi) {
    HFONT font = dialog_layout::make_font(dpi, false);
    if (font) {
        HANDLE previous = GetPropW(hwnd, L"MyDMProgressFont");
        if (SetPropW(hwnd, L"MyDMProgressFont", font)) {
            for (HWND child = GetWindow(hwnd, GW_CHILD); child;
                 child = GetWindow(child, GW_HWNDNEXT))
                SendMessageW(child, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
            if (previous) DeleteObject(previous);
        } else {
            DeleteObject(font);
        }
    }
    HWND list = GetDlgItem(hwnd, kProgSlotList);
    if (list) {
        ListView_SetColumnWidth(list, 0, px_at(40, dpi));
        ListView_SetColumnWidth(list, 1, px_at(110, dpi));
        ListView_SetColumnWidth(list, 2, px_at(330, dpi));
    }
}

inline void progress_layout(HWND hwnd, ProgressWindow* window) {
    RECT client{};
    if (!GetClientRect(hwnd, &client) || !client.right || !client.bottom) return;
    const int dpi = dpi_for_window(hwnd);
    auto px = [dpi](int n) { return px_at(n, dpi); };
    auto place = [](HWND child, int x, int y, int width, int height) {
        if (child) MoveWindow(child, x, y, width, height, TRUE);
    };
    const int margin = px(14), right = client.right - margin, width = right - margin;
    place(window->tab_strip, margin, px(12), width, px(26));
    // The inline fallback needs its own row even in compact mode.
    const int offset = GetWindowTextLengthW(window->tab_message) ? px(22) : 0;
    ShowWindow(window->tab_message, offset ? SW_SHOW : SW_HIDE);
    if (offset) place(window->tab_message, margin, px(42), width, px(18));
    place(window->url_edit, margin, px(46) + offset, width, px(24));
    HWND values[] = {window->status_value, window->size_value, window->done_value,
                     window->rate_value, window->eta_value, window->resume_value};
    for (int i = 0; i < 6; ++i) {
        int y = px(78 + i * 21) + offset;
        place(window->labels[i], margin, y, px(164), px(20));
        place(values[i], px(186), y, right - px(186), px(20));
    }
    // 1px EDGE frame around the URL field and the two-column metadata grid.
    window->info_frame = RECT{margin - 4, px(42) + offset, right + 4,
                              px(78 + 5 * 21 + 20) + offset + 4};
    InvalidateRect(hwnd, &window->info_frame, FALSE);
    // Speed Limiter panel: one IDM-style row per control, same frame area.
    place(window->speed_rate_label, margin, px(50) + offset, px(120), px(18));
    place(window->speed_rate_value, px(140), px(50) + offset, right - px(140),
          px(18));
    place(window->speed_use_check, margin, px(78) + offset, width, px(22));
    place(window->speed_max_label, margin, px(108) + offset, px(160), px(20));
    place(window->speed_limit_edit, px(178), px(105) + offset, px(90), px(24));
    place(window->speed_unit_label, px(274), px(108) + offset, px(100), px(20));
    place(window->speed_remember_check, margin, px(138) + offset, width,
          px(36));
    place(window->speed_hide_button, right - px(100), px(174) + offset,
          px(100), px(26));
    // "Options on completion" panel, same frame area.
    place(window->options_save_label, margin, px(50) + offset, px(56), px(18));
    place(window->options_save_edit, px(72), px(47) + offset, right - px(72),
          px(22));
    place(window->options_show_check, margin, px(72) + offset, width, px(22));
    place(window->options_show_hint, px(32), px(92) + offset, width - px(18),
          px(16));
    place(window->options_divider, margin, px(108) + offset, width, px(2));
    place(window->options_hint, margin, px(114) + offset, width - px(110),
          px(28));
    place(window->options_hide_button, right - px(100), px(182) + offset,
          px(100), px(24));
    place(window->options_exit_check, margin, px(144) + offset, width, px(22));
    place(window->options_power_check, margin, px(166) + offset, px(200),
          px(22));
    place(window->options_power_combo, px(220), px(164) + offset, px(180),
          px(140));
    place(window->options_force_check, margin, px(186) + offset, width,
          px(20));
    const int buttons = window->presenter.details ? px(236) + offset
                                                   : client.bottom - margin - px(28);
    place(window->bar, margin, buttons - px(26), width, px(18));
    place(window->details_button, margin, buttons, px(140), px(28));
    place(window->pause_button, right - px(208), buttons, px(100), px(28));
    place(GetDlgItem(hwnd, kProgCancel), right - px(100), buttons, px(100), px(28));
    if (!window->presenter.details) return;
    place(window->threads_label, margin, px(274) + offset, width, px(20));
    place(window->segment_bar, margin, px(298) + offset, width, px(16));
    const int list_y = px(322) + offset;
    place(window->slot_list, margin, list_y, width, client.bottom - margin - list_y);
    if (window->segment_bar) InvalidateRect(window->segment_bar, nullptr, TRUE);
}

// Tab strip index -> logical page id: 0 = Download status grid, 1 = Speed
// Limiter, 2 = Options on completion. Both extra tabs can be hidden in any
// order, so walk the surviving pages in their original order.
inline int progress_page_for_index(int index, bool speed_removed,
                                   bool options_removed) {
    int page = 0;
    for (int candidate = 0; candidate < 3; ++candidate) {
        if (candidate == 1 && speed_removed) continue;
        if (candidate == 2 && options_removed) continue;
        if (page == index) return candidate;
        ++page;
    }
    return 0;
}

inline void progress_enable_speed_controls(ProgressWindow* window,
                                           bool enabled) {
    if (!window) return;
    EnableWindow(window->speed_max_label, enabled);
    EnableWindow(window->speed_limit_edit, enabled);
    EnableWindow(window->speed_unit_label, enabled);
}

// The "Show download complete dialog" checkbox gates the completion actions
// (IDM greys them out while the popup is on); "Force" is a child of the
// power checkbox.
inline void progress_enable_completion_controls(ProgressWindow* window) {
    if (!window) return;
    const bool dialog = window->options_show_check &&
        SendMessageW(window->options_show_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED;
    const bool power = !dialog && window->options_power_check &&
        SendMessageW(window->options_power_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED;
    EnableWindow(window->options_exit_check, !dialog);
    EnableWindow(window->options_power_check, !dialog);
    EnableWindow(window->options_hint, !dialog);
    EnableWindow(window->options_power_combo, power);
    EnableWindow(window->options_force_check, power);
}

// Tab page -> widgets: 0 = Download status grid, 1 = Speed Limiter panel,
// 2 = Options on completion panel. The info frame itself is always painted.
inline void progress_apply_tab_visibility(ProgressWindow* window, int page) {
    if (!window) return;
    window->speed_panel_visible = page == 1;
    const int grid = page == 0 ? SW_SHOW : SW_HIDE;
    if (window->url_edit) ShowWindow(window->url_edit, grid);
    HWND values[] = {window->status_value, window->size_value,
                     window->done_value, window->rate_value,
                     window->eta_value, window->resume_value};
    for (int i = 0; i < 6; ++i) {
        if (window->labels[i]) ShowWindow(window->labels[i], grid);
        if (values[i]) ShowWindow(values[i], grid);
    }
    HWND speed[] = {window->speed_rate_label, window->speed_rate_value,
                    window->speed_use_check, window->speed_max_label,
                    window->speed_limit_edit, window->speed_unit_label,
                    window->speed_remember_check, window->speed_hide_button};
    for (HWND child : speed)
        if (child) ShowWindow(child, page == 1 ? SW_SHOW : SW_HIDE);
    HWND options[] = {window->options_save_label, window->options_save_edit,
                      window->options_show_check, window->options_show_hint,
                      window->options_divider, window->options_hint,
                      window->options_exit_check, window->options_power_check,
                      window->options_power_combo, window->options_force_check,
                      window->options_hide_button};
    for (HWND child : options)
        if (child) ShowWindow(child, page == 2 ? SW_SHOW : SW_HIDE);
    if (page == 1) {
        const bool on = window->speed_use_check &&
            SendMessageW(window->speed_use_check, BM_GETCHECK, 0, 0) ==
                BST_CHECKED;
        progress_enable_speed_controls(window, on);
    }
    if (page == 2) progress_enable_completion_controls(window);
}

// "Hide tab" button: delete the tab that owns `page` from this window's
// strip (session-only) and show whatever remains selected.
inline void progress_hide_tab(ProgressWindow* window, int page) {
    if (!window || !window->tab_strip) return;
    if (page == 1 ? window->speed_tab_removed : window->options_tab_removed)
        return;
    int index = -1;
    for (int i = 0; i < TabCtrl_GetItemCount(window->tab_strip); ++i)
        if (progress_page_for_index(i, window->speed_tab_removed,
                                    window->options_tab_removed) == page) {
            index = i;
            break;
        }
    if (index < 0) return;
    const int selected = TabCtrl_GetCurSel(window->tab_strip);
    TabCtrl_DeleteItem(window->tab_strip, index);
    if (page == 1) window->speed_tab_removed = true;
    else window->options_tab_removed = true;
    if (selected == index) TabCtrl_SetCurSel(window->tab_strip, 0);
    else if (selected > index)
        TabCtrl_SetCurSel(window->tab_strip, selected - 1);
    const int page_now = progress_page_for_index(
        TabCtrl_GetCurSel(window->tab_strip), window->speed_tab_removed,
        window->options_tab_removed);
    progress_apply_tab_visibility(window, page_now);
}

// Compose the panel state into CompletionOptions. While "Show download
// complete dialog" is checked the action controls are greyed out and their
// values are not applied (IDM treats them as unavailable). Unavailable power
// choices are listed in the combo but map to none here.
inline completion_actions::CompletionOptions progress_completion_options(
        ProgressWindow* window) {
    using completion_actions::PowerAction;
    completion_actions::CompletionOptions options;
    options.show_dialog = window->options_show_check &&
        SendMessageW(window->options_show_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED;
    options.exit_app = window->options_exit_check &&
        SendMessageW(window->options_exit_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED;
    if (window->options_power_check &&
        SendMessageW(window->options_power_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED) {
        int index = int(SendMessageW(window->options_power_combo,
                                     CB_GETCURSEL, 0, 0));
        if (index >= 0) {
            options.power = static_cast<PowerAction>(SendMessageW(
                window->options_power_combo, CB_GETITEMDATA, index, 0));
            if ((options.power == PowerAction::sleep &&
                 !window->input.sleep_available) ||
                (options.power == PowerAction::hibernate &&
                 !window->input.hibernate_available))
                options.power = PowerAction::none;
        }
    }
    options.force = window->options_force_check &&
        SendMessageW(window->options_force_check, BM_GETCHECK, 0, 0) ==
            BST_CHECKED;
    // No open-file control in this tab: keep the last shown value so an
    // unrelated toggle never erases it.
    options.open_file = window->completion_open_file;
    if (options.show_dialog) {
        options.exit_app = false;
        options.power = PowerAction::none;
        options.force = false;
    }
    return options;
}

inline void progress_apply_completion_options(ProgressWindow* window) {
    if (window->input.set_completion_callback)
        window->input.set_completion_callback(
            window->input.callback_context, window->input.task_id,
            progress_completion_options(window));
}

inline void progress_apply_details_visibility(ProgressWindow* window) {
    int show = window->presenter.details ? SW_SHOW : SW_HIDE;
    for (HWND control : window->detail_controls)
        if (control && IsWindow(control)) ShowWindow(control, show);
    set_status_text(window->details_button,
                    window->presenter.details ? "<< Hide details"
                                              : "Show details >>");
    if (window->hwnd && IsWindow(window->hwnd)) {
        int dpi = dpi_for_window(window->hwnd);
        RECT area{};
        GetWindowRect(window->hwnd, &area);
        progress_resize(window->hwnd, window->presenter.details, dpi, area,
                        progress_outer_size(window->presenter.details, dpi));
        progress_layout(window->hwnd, window);
    }
}

inline LRESULT CALLBACK progress_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                      LPARAM lparam) {
    auto* window = reinterpret_cast<ProgressWindow*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        window = static_cast<ProgressWindow*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(window));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!window) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_ACTIVATE && LOWORD(wparam) == WA_INACTIVE) {
        // The progress window is a peer, not an owner: when another window
        // (the main GUI, or any app) takes activation, drop behind it instead
        // of hovering above. Clicking the progress window raises it again.
        SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0,
                     SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        return 0;
    }
    if (msg == WM_CREATE) {
        // Create once; progress_layout owns all bounds in both modes.
        auto control = [hwnd](const wchar_t* klass, const wchar_t* text, DWORD style,
                              int id, DWORD ex_style = 0) {
            return CreateWindowExW(ex_style, klass, text, WS_CHILD | WS_VISIBLE | style,
                                   0, 0, 0, 0, hwnd, menu_id(id), GetModuleHandleW(nullptr), nullptr);
        };
        window->tab_strip = control(WC_TABCONTROLW, L"",
                                    WS_TABSTOP | WS_CLIPSIBLINGS, kProgTab0);
        if (window->tab_strip) {
            const auto& tabs = progress_tab_names();
            for (int i = 0; i < 3; ++i) {
                TCITEMW item{};
                item.mask = TCIF_TEXT;
                std::wstring wide = to_wide(tabs[i]);
                item.pszText = wide.data();
                TabCtrl_InsertItem(window->tab_strip, i, &item);
            }
        }
        window->tab_message = control(L"STATIC", L"", SS_LEFT, kProgTabMessage);
        window->url_edit = control(L"EDIT", L"", WS_TABSTOP | ES_READONLY | ES_AUTOHSCROLL,
                                   kProgUrl, WS_EX_CLIENTEDGE);
        const wchar_t* labels[] = {L"Status", L"File size", L"Downloaded",
                                   L"Transfer rate", L"Time left",
                                   L"Resume capability"};
        HWND* values[] = {&window->status_value, &window->size_value,
                          &window->done_value, &window->rate_value,
                          &window->eta_value, &window->resume_value};
        for (int i = 0; i < 6; ++i) {
            window->labels[i] = control(L"STATIC", labels[i], SS_LEFT, 0);
            *values[i] = control(L"STATIC", L"", SS_LEFT, 0);
        }
        // Speed Limiter tab panel (IDM reference): hidden until its tab is
        // selected; the same info frame surrounds it.
        window->speed_rate_label = control(L"STATIC", L"Transfer rate",
                                           SS_LEFT, 0);
        window->speed_rate_value = control(L"STATIC", L"0 B/sec", SS_LEFT, 0);
        window->speed_use_check = control(L"BUTTON", L"Use Speed Limiter",
            WS_TABSTOP | BS_AUTOCHECKBOX, kProgSpeedUse);
        window->speed_max_label = control(L"STATIC",
            L"Maximum download speed:", SS_LEFT, 0);
        window->speed_limit_edit = control(L"EDIT", L"",
            WS_TABSTOP | ES_AUTOHSCROLL, kProgSpeedEdit, WS_EX_CLIENTEDGE);
        if (window->speed_limit_edit)
            SendMessageW(window->speed_limit_edit, EM_SETCUEBANNER, TRUE,
                         reinterpret_cast<LPARAM>(L"1500"));
        window->speed_unit_label = control(L"STATIC", L"KBytes/sec",
                                           SS_LEFT, 0);
        window->speed_remember_check = control(L"BUTTON",
            L"Remember Speed Limiter settings for this file\non download stop/resume",
            WS_TABSTOP | BS_AUTOCHECKBOX | BS_MULTILINE, kProgSpeedRemember);
        if (window->speed_remember_check)
            SendMessageW(window->speed_remember_check, BM_SETCHECK,
                         BST_CHECKED, 0);
        window->speed_hide_button = control(L"BUTTON", L"Hide tab",
                                            WS_TABSTOP, kProgSpeedHide);
        // "Options on completion" tab panel.
        window->options_save_label = control(L"STATIC", L"Save To:",
                                             SS_LEFT, 0);
        window->options_save_edit = control(L"EDIT", L"",
            WS_TABSTOP | ES_READONLY | ES_AUTOHSCROLL, 0, WS_EX_CLIENTEDGE);
        window->options_show_check = control(L"BUTTON",
            L"Show download complete dialog", WS_TABSTOP | BS_AUTOCHECKBOX,
            kProgOptionsShow);
        window->options_show_hint = control(L"STATIC",
            L"Unchecked: never show the completion popup for this download.",
            SS_LEFT, 0);
        window->options_divider = control(L"STATIC", L"", SS_ETCHEDHORZ, 0);
        window->options_hint = control(L"STATIC",
            L"These settings are unavailable when \u201CShow download complete dialog\u201D is turned on",
            SS_LEFT, 0);
        window->options_exit_check = control(L"BUTTON",
            L"Exit MyDM when done", WS_TABSTOP | BS_AUTOCHECKBOX,
            kProgOptionsExit);
        window->options_power_check = control(L"BUTTON",
            L"Turn off computer when done", WS_TABSTOP | BS_AUTOCHECKBOX,
            kProgOptionsPower);
        window->options_power_combo = control(L"COMBOBOX", L"",
            WS_TABSTOP | CBS_DROPDOWNLIST | WS_VSCROLL, kProgOptionsCombo);
        if (window->options_power_combo) {
            struct { const wchar_t* text;
                     completion_actions::PowerAction action; } items[] = {
                {L"Shut down", completion_actions::PowerAction::shutdown},
                {L"Sleep", completion_actions::PowerAction::sleep},
                {L"Hibernate", completion_actions::PowerAction::hibernate}};
            for (const auto& item : items) {
                // Unavailable actions stay listed but are suffixed; the
                // apply step maps them to PowerAction::none.
                std::wstring label = item.text;
                if ((item.action == completion_actions::PowerAction::sleep &&
                     !window->input.sleep_available) ||
                    (item.action ==
                         completion_actions::PowerAction::hibernate &&
                     !window->input.hibernate_available))
                    label += L" (not available)";
                int index = int(SendMessageW(window->options_power_combo,
                    CB_ADDSTRING, 0,
                    reinterpret_cast<LPARAM>(label.c_str())));
                SendMessageW(window->options_power_combo, CB_SETITEMDATA,
                             index, static_cast<LPARAM>(item.action));
            }
            SendMessageW(window->options_power_combo, CB_SETCURSEL, 0, 0);
        }
        window->options_force_check = control(L"BUTTON",
            L"Force processes to terminate", WS_TABSTOP | BS_AUTOCHECKBOX,
            kProgOptionsForce);
        window->options_hide_button = control(L"BUTTON", L"Hide tab",
                                              WS_TABSTOP, kProgOptionsHide);
        window->bar = control(PROGRESS_CLASSW, L"", PBS_SMOOTH, kProgBar);
        if (window->bar) {
            SendMessageW(window->bar, PBM_SETRANGE32, 0, 10000);
            SetWindowSubclass(window->bar, flat_progress_proc, 4, 0);
        }
        window->details_button = control(L"BUTTON", L"<< Hide details", WS_TABSTOP, kProgDetails);
        control(L"BUTTON", L"Cancel", WS_TABSTOP, kProgCancel);
        window->pause_button = control(L"BUTTON", L"Pause", WS_TABSTOP, kProgPause);
        window->threads_label = control(
            L"STATIC", L"Start positions and download progress by connections",
            SS_LEFT, 0);
        window->detail_controls = {window->threads_label};
        // The bar paints its own 1px EDGE frame; a WS_EX_CLIENTEDGE would
        // add the white 3D sunken box around it in dark mode.
        window->segment_bar = control(L"MyDMNativeSegmentBar", L"", 0, kProgSegmentBar);
        if (window->segment_bar) {
            SetWindowLongPtrW(window->segment_bar, GWLP_USERDATA,
                              reinterpret_cast<LONG_PTR>(window));
            window->detail_controls.push_back(window->segment_bar);
        }
        window->slot_list = control(WC_LISTVIEWW, L"", WS_TABSTOP | LVS_REPORT | LVS_SINGLESEL,
                                    kProgSlotList, WS_EX_CLIENTEDGE);
        if (window->slot_list) {
            const wchar_t* cols[] = {L"N.", L"Downloaded", L"Info"};
            for (int i = 0; i < 3; ++i) {
                LVCOLUMNW column{};
                column.mask = LVCF_TEXT;
                column.pszText = const_cast<LPWSTR>(cols[i]);
                SendMessageW(window->slot_list, LVM_INSERTCOLUMNW, i,
                             reinterpret_cast<LPARAM>(&column));
            }
            window->detail_controls.push_back(window->slot_list);
        }
        progress_set_dpi(hwnd, dpi_for_window(hwnd));
        progress_apply_tab_visibility(window, 0);
        return 0;
    }
    if (msg == WM_GETMINMAXINFO) {
        SIZE minimum = progress_outer_size(window->presenter.details, dpi_for_window(hwnd), true);
        reinterpret_cast<MINMAXINFO*>(lparam)->ptMinTrackSize = {minimum.cx, minimum.cy};
        return 0;
    }
    if (msg == WM_SIZE && wparam != SIZE_MINIMIZED) {
        progress_layout(hwnd, window);
        return 0;
    }
    if (msg == WM_PAINT) {
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(hwnd, &paint);
        if (dc && window->info_frame.right > window->info_frame.left) {
            HBRUSH edge = CreateSolidBrush(native_theme_controls::palette(
                native_theme_controls::current_dark(hwnd)).edge);
            FrameRect(dc, &window->info_frame, edge);
            DeleteObject(edge);
        }
        EndPaint(hwnd, &paint);
        return 0;
    }
    if (msg == WM_DPICHANGED && lparam) {
        const RECT& r = *reinterpret_cast<RECT*>(lparam);
        progress_set_dpi(hwnd, LOWORD(wparam));
        progress_resize(hwnd, window->presenter.details, LOWORD(wparam), r,
                        {r.right - r.left, r.bottom - r.top});
        progress_layout(hwnd, window);
        return 0;
    }
    if (msg == WM_NCDESTROY) {
        if (HANDLE font = RemovePropW(hwnd, L"MyDMProgressFont")) DeleteObject(font);
    }
    if (msg == WM_NOTIFY) {
        auto* notice = reinterpret_cast<NMHDR*>(lparam);
        if (notice && notice->hwndFrom == window->tab_strip &&
            notice->code == TCN_SELCHANGE) {
            // Both extra tabs are real panels now; map the strip index with
            // any hidden tabs accounted for.
            const int page = progress_page_for_index(
                TabCtrl_GetCurSel(window->tab_strip),
                window->speed_tab_removed, window->options_tab_removed);
            set_status_text(window->tab_message, "");
            progress_apply_tab_visibility(window, page);
            progress_layout(hwnd, window);
            return 0;
        }
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kProgSpeedUse) {
            bool checked = SendMessageW(window->speed_use_check, BM_GETCHECK,
                                        0, 0) == BST_CHECKED;
            double rate = 0;
            if (checked) {
                rate = parse_kbps_text(edit_text(window->speed_limit_edit));
                if (rate <= 0) {  // empty/invalid: stay off, no beep
                    SendMessageW(window->speed_use_check, BM_SETCHECK,
                                 BST_UNCHECKED, 0);
                    checked = false;
                }
            }
            progress_enable_speed_controls(window, checked);
            if (window->input.set_speed_limit_callback)
                window->input.set_speed_limit_callback(
                    window->input.callback_context, window->input.task_id,
                    checked ? rate : 0.0, window->remember_limit);
            return 0;
        }
        if (id == kProgSpeedRemember) {
            window->remember_limit =
                SendMessageW(window->speed_remember_check, BM_GETCHECK, 0, 0)
                == BST_CHECKED;
            return 0;
        }
        if (id == kProgSpeedHide || id == kProgOptionsHide) {
            // Session-only: drop the tab from this window's strip.
            progress_hide_tab(window, id == kProgSpeedHide ? 1 : 2);
            progress_layout(hwnd, window);
            return 0;
        }
        if (id == kProgOptionsShow || id == kProgOptionsExit ||
            id == kProgOptionsPower || id == kProgOptionsForce ||
            (id == kProgOptionsCombo && HIWORD(wparam) == CBN_SELCHANGE)) {
            progress_enable_completion_controls(window);
            progress_apply_completion_options(window);
            return 0;
        }
        if (id == kProgDetails) {
            window->presenter.toggle_details();
            progress_apply_details_visibility(window);
            return 0;
        }
        if (id == kProgPause) {
            if (window->input.toggle_pause_callback)
                window->input.toggle_pause_callback(
                    window->input.callback_context, window->input.task_id);
            return 0;
        }
        if (id == kProgCancel) {
            if (window->input.cancel_callback)
                window->input.cancel_callback(window->input.callback_context,
                                              window->input.task_id);
            window->visible = false;
            ShowWindow(hwnd, SW_HIDE);  // main.py: cancel closes (withdraws)
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        window->visible = false;  // main.py:858 withdraw, not destroy
        ShowWindow(hwnd, SW_HIDE);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_progress_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = progress_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeProgressDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

inline void progress_write_text(HWND control, const std::string& text) {
    if (!control || !IsWindow(control)) return;
    if (edit_text(control) != text)
        SetWindowTextW(control, to_wide(text).c_str());
}

inline void progress_rebuild_slot_rows(ProgressWindow* window,
                                       const ProgressView& view) {
    if (!window->slot_list || !IsWindow(window->slot_list)) return;
    ListView_DeleteAllItems(window->slot_list);
    for (size_t i = 0; i < view.slot_rows.size(); ++i) {
        LVITEMW item{};
        item.mask = LVIF_TEXT;
        item.iItem = static_cast<int>(i);
        std::wstring number = std::to_wstring(i + 1);
        item.pszText = number.data();
        ListView_InsertItem(window->slot_list, &item);
        auto set_sub = [&](int sub, const std::string& value) {
            std::wstring wide = to_wide(value);
            LVITEMW sub_item{};
            sub_item.mask = LVIF_TEXT;
            sub_item.iItem = static_cast<int>(i);
            sub_item.iSubItem = sub;
            sub_item.pszText = wide.data();
            SendMessageW(window->slot_list, LVM_SETITEMTEXTW,
                         static_cast<WPARAM>(i),
                         reinterpret_cast<LPARAM>(&sub_item));
        };
        set_sub(1, format_size_display(view.slot_rows[i].amount));
        set_sub(2, view.slot_rows[i].info);
    }
}

// Snapshot -> checkbox/combo writes: only when the value actually changed
// and the user is not interacting with that control.
inline void progress_check_button(HWND button, bool checked) {
    if (!button || GetFocus() == button) return;
    const bool current = SendMessageW(button, BM_GETCHECK, 0, 0) == BST_CHECKED;
    if (current == checked) return;
    SendMessageW(button, BM_SETCHECK,
                 checked ? BST_CHECKED : BST_UNCHECKED, 0);
}

inline void progress_select_power(HWND combo,
                                  completion_actions::PowerAction action) {
    if (!combo || GetFocus() == combo) return;
    const int count = int(SendMessageW(combo, CB_GETCOUNT, 0, 0));
    for (int i = 0; i < count; ++i) {
        if (static_cast<completion_actions::PowerAction>(SendMessageW(
                combo, CB_GETITEMDATA, i, 0)) != action) continue;
        if (int(SendMessageW(combo, CB_GETCURSEL, 0, 0)) != i)
            SendMessageW(combo, CB_SETCURSEL, i, 0);
        return;
    }
}

// --- Columns / Toolbar list dialogs -----------------------------------------

constexpr int kColsList = 6401, kColsToggle = 6402, kColsUp = 6403,
              kColsDown = 6404, kColsWidth = 6405, kColsSetWidth = 6406,
              kColsOk = 6407, kColsCancel = 6408;

struct ColumnsState {
    ColumnsDialogInput input;
    ColumnsDialogResult result;
    HWND list = nullptr, width = nullptr;
};

inline void columns_refresh_list(ColumnsState* state) {
    if (!state->list) return;
    SendMessageW(state->list, LB_RESETCONTENT, 0, 0);
    for (const ColumnEntry& entry : state->input.entries)
        SendMessageW(state->list, LB_ADDSTRING, 0,
                     reinterpret_cast<LPARAM>(to_wide(column_label(entry)).c_str()));
}

inline int listbox_selected(HWND list) {
    return static_cast<int>(SendMessageW(list, LB_GETCURSEL, 0, 0));
}

inline bool columns_apply_selection(ColumnsState* state, int index) {
    if (state->input.entries.empty()) return false;
    if (index < 0 || static_cast<size_t>(index) >= state->input.entries.size())
        return false;
    SendMessageW(state->list, LB_SETCURSEL, static_cast<WPARAM>(index), 0);
    SetWindowTextW(state->width,
                   to_wide(std::to_string(
                               state->input.entries[static_cast<size_t>(index)].width))
                       .c_str());
    return true;
}

inline LRESULT CALLBACK columns_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                     LPARAM lparam) {
    auto* state = reinterpret_cast<ColumnsState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<ColumnsState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        state->list = CreateWindowExW(
            WS_EX_CLIENTEDGE, L"LISTBOX", L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL | LBS_NOTIFY,
            px_for(hwnd, 14), px_for(hwnd, 12), px_for(hwnd, 420),
            px_for(hwnd, 260), hwnd, menu_id(kColsList), GetModuleHandleW(nullptr), nullptr);
        if (state->list)
            SendMessageW(state->list, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        columns_refresh_list(state);
        add_control(L"BUTTON", L"Show / Hide", WS_TABSTOP, 14, 280, 100, 26, hwnd,
                    kColsToggle, font);
        add_control(L"BUTTON", L"Move up", WS_TABSTOP, 118, 280, 80, 26, hwnd,
                    kColsUp, font);
        add_control(L"BUTTON", L"Move down", WS_TABSTOP, 202, 280, 90, 26, hwnd,
                    kColsDown, font);
        add_control(L"STATIC", L"Width:", SS_LEFT, 298, 284, 40, 20, hwnd, 0, font);
        state->width = add_edit(hwnd, "100", 0, 340, 280, 40, 24, kColsWidth, font);
        add_control(L"BUTTON", L"Set", WS_TABSTOP, 384, 280, 50, 26, hwnd,
                    kColsSetWidth, font);
        add_ok_cancel(hwnd, kColsOk, kColsCancel, 318, 434, font);
        columns_apply_selection(state, 0);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kColsList && HIWORD(wparam) == LBN_SELCHANGE) {
            columns_apply_selection(state, listbox_selected(state->list));
            return 0;
        }
        if (id == kColsToggle) {
            int index = listbox_selected(state->list);
            if (toggle_column_entry(state->input.entries, index)) {
                columns_refresh_list(state);
                columns_apply_selection(state, index);
            }
            return 0;
        }
        if (id == kColsUp || id == kColsDown) {
            int index = listbox_selected(state->list);
            int moved = move_column_entry(state->input.entries, index,
                                          id == kColsUp ? -1 : 1);
            if (moved >= 0) {
                columns_refresh_list(state);
                columns_apply_selection(state, moved);
            }
            return 0;
        }
        if (id == kColsSetWidth) {
            int index = listbox_selected(state->list);
            // Python silently ignores non-numeric width text (1435-1444).
            if (set_column_width(state->input.entries, index,
                                 edit_text(state->width))) {
                columns_refresh_list(state);
                columns_apply_selection(state, index);
            }
            return 0;
        }
        if (id == kColsOk || id == IDOK) {
            state->result = collect_columns(state->input.entries);
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kColsCancel || id == IDCANCEL) {
            state->result = ColumnsDialogResult{};
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result = ColumnsDialogResult{};
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_columns_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = columns_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeColumnsDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

constexpr int kToolList = 6501, kToolToggle = 6502, kToolUp = 6503,
              kToolDown = 6504, kToolSize = 6505, kToolOk = 6506,
              kToolCancel = 6507;

struct ToolbarState {
    ToolbarDialogInput input;
    ToolbarDialogResult result;
    HWND list = nullptr, size_combo = nullptr;
};

inline void toolbar_refresh_list(ToolbarState* state) {
    if (!state->list) return;
    SendMessageW(state->list, LB_RESETCONTENT, 0, 0);
    for (const ToolbarEntry& entry : state->input.entries)
        SendMessageW(state->list, LB_ADDSTRING, 0,
                     reinterpret_cast<LPARAM>(
                         to_wide(toolbar_entry_label(entry)).c_str()));
}

inline LRESULT CALLBACK toolbar_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                     LPARAM lparam) {
    auto* state = reinterpret_cast<ToolbarState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<ToolbarState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        add_control(L"STATIC",
                    L"Check the buttons to show. Use Move Up / Move Down to "
                    L"change their order.",
                    SS_LEFT, 14, 12, 366, 36, hwnd, 0, font);
        state->list = CreateWindowExW(
            WS_EX_CLIENTEDGE, L"LISTBOX", L"",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL | LBS_NOTIFY,
            px_for(hwnd, 14), px_for(hwnd, 52), px_for(hwnd, 366),
            px_for(hwnd, 260), hwnd, menu_id(kToolList), GetModuleHandleW(nullptr), nullptr);
        if (state->list)
            SendMessageW(state->list, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
        toolbar_refresh_list(state);
        SendMessageW(state->list, LB_SETCURSEL, 0, 0);
        add_control(L"BUTTON", L"Show / Hide", WS_TABSTOP, 14, 320, 100, 26, hwnd,
                    kToolToggle, font);
        add_control(L"BUTTON", L"Move up", WS_TABSTOP, 118, 320, 80, 26, hwnd,
                    kToolUp, font);
        add_control(L"BUTTON", L"Move down", WS_TABSTOP, 202, 320, 90, 26, hwnd,
                    kToolDown, font);
        add_control(L"STATIC", L"Button size:", SS_LEFT, 14, 354, 90, 20, hwnd, 0,
                    font);
        std::vector<std::string> sizes;
        for (const ToolbarSizeChoice& choice : toolbar_size_choices())
            sizes.push_back(choice.label);
        state->size_combo = add_combo(
            hwnd, sizes,
            toolbar_size_choices()[static_cast<size_t>(
                toolbar_size_choice_index(state->input.toolbar_scale))]
                .label,
            true, 110, 352, 180, kToolSize, font);
        add_ok_cancel(hwnd, kToolOk, kToolCancel, 402, 380, font);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kToolToggle) {
            int index = listbox_selected(state->list);
            if (toggle_toolbar_entry(state->input.entries, index)) {
                toolbar_refresh_list(state);
                SendMessageW(state->list, LB_SETCURSEL,
                             static_cast<WPARAM>(index), 0);
            }
            return 0;
        }
        if (id == kToolUp || id == kToolDown) {
            int index = listbox_selected(state->list);
            int moved = move_toolbar_entry(state->input.entries, index,
                                           id == kToolUp ? -1 : 1);
            if (moved >= 0) {
                toolbar_refresh_list(state);
                SendMessageW(state->list, LB_SETCURSEL,
                             static_cast<WPARAM>(moved), 0);
            }
            return 0;
        }
        if (id == kToolOk || id == IDOK) {
            state->result = collect_toolbar(
                state->input.entries,
                toolbar_scale_for_choice(combo_text(state->size_combo)));
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kToolCancel || id == IDCANCEL) {
            state->result = ToolbarDialogResult{};
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result = ToolbarDialogResult{};
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_toolbar_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = toolbar_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeToolbarDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Category dialog --------------------------------------------------------

constexpr int kCatName = 6601, kCatExtensions = 6602, kCatFolder = 6603,
              kCatOk = 6604, kCatCancel = 6605;

struct CategoryState {
    CategoryDialogInput input;
    CategoryDialogResult result;
    HWND name = nullptr, extensions = nullptr, folder = nullptr;
};

inline LRESULT CALLBACK category_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                      LPARAM lparam) {
    auto* state = reinterpret_cast<CategoryState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<CategoryState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        auto row = [&](const wchar_t* label, int y, const std::string& value,
                       int id) {
            add_control(L"STATIC", label, SS_LEFT, 14, y + 3, 110, 20, hwnd, 0,
                        font);
            return add_edit(hwnd, value, 0, 130, y, 304, 24, id, font);
        };
        state->name = row(L"Name:", 14, state->input.name, kCatName);
        state->extensions =
            row(L"Extensions:", 46, state->input.extensions, kCatExtensions);
        state->folder = row(L"Folder:", 78, state->input.folder, kCatFolder);
        add_control(L"STATIC",
                    L"Folder is relative to the base download directory.",
                    SS_LEFT, 14, 112, 400, 20, hwnd, 0, font);
        add_ok_cancel(hwnd, kCatOk, kCatCancel, 142, 434, font);
        if (state->name) SetFocus(state->name);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kCatOk || id == IDOK) {
            CategoryDialogInput values;
            values.name = edit_text(state->name);
            values.extensions = edit_text(state->extensions);
            values.folder = edit_text(state->folder);
            // Python _ok always destroys; manage_categories then silently
            // drops an empty name. collect_category mirrors that outcome
            // (accepted=false, error="") -- no message is shown.
            collect_category(values, state->result);
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kCatCancel || id == IDCANCEL) {
            state->result = CategoryDialogResult{};
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result = CategoryDialogResult{};
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_category_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = category_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeCategoryDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Drop target (modeless, topmost) ----------------------------------------

constexpr int kDropText = 6701, kDropAdd = 6702;

inline LRESULT CALLBACK drop_target_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                         LPARAM lparam) {
    auto* window = reinterpret_cast<DropTargetWindow*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        window = static_cast<DropTargetWindow*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(window));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!window) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        add_control(L"STATIC", L"Paste or type download links (one per line):",
                    SS_LEFT, 12, 12, 380, 20, hwnd, 0, font);
        HWND text = add_edit(hwnd, window->model.text,
                             ES_MULTILINE | ES_AUTOVSCROLL | WS_VSCROLL, 12, 34,
                             396, 120, kDropText, font);
        add_control(L"BUTTON", L"Add downloads", WS_TABSTOP | BS_DEFPUSHBUTTON,
                    288, 162, 120, 28, hwnd, kDropAdd, font);
        if (text) SetFocus(text);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kDropAdd || id == IDOK) {
            HWND text = GetDlgItem(hwnd, kDropText);
            drop_target_submit_model(window->model, edit_text(text));
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        drop_target_discard_model(window->model);
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        window->hwnd = nullptr;
        window->model.open = false;
        window->model.visible = false;
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_drop_target_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = drop_target_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeDropTarget";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Help topic dialog ------------------------------------------------------

constexpr int kHelpBody = 6801, kHelpOk = 6802;

struct HelpState {
    HelpTopic topic;
};

inline LRESULT CALLBACK help_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                  LPARAM lparam) {
    auto* state = reinterpret_cast<HelpState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<HelpState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        // The body is stored with \n; the edit control wants \r\n.
        std::string body;
        for (char c : state->topic.body) {
            if (c == '\n') body += "\r\n";
            else body += c;
        }
        add_edit(hwnd, body, ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL, 14,
                 12, 492, 200, kHelpBody, font);
        add_control(L"BUTTON", L"OK", WS_TABSTOP | BS_DEFPUSHBUTTON, 406, 222,
                    100, 28, hwnd, kHelpOk, font);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kHelpOk || id == IDOK || id == IDCANCEL) {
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

inline bool ensure_help_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = help_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeHelpDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- Font chooser fallback dialog -------------------------------------------

constexpr int kFontFamily = 6901, kFontSize = 6902, kFontOk = 6903,
              kFontCancel = 6904, kFontStatus = 6905;

struct FontState {
    FontChoiceInput input;
    FontChoiceResult result;
    HWND family = nullptr, size = nullptr, status = nullptr;
};

inline LRESULT CALLBACK font_fallback_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                           LPARAM lparam) {
    auto* state = reinterpret_cast<FontState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<FontState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        FontChoiceInput in = normalized_font_input(state->input);
        add_control(L"STATIC", L"Font family:", SS_LEFT, 14, 16, 100, 20, hwnd, 0,
                    font);
        state->family = add_edit(hwnd, in.family, 0, 120, 14, 274, 24,
                                 kFontFamily, font);
        add_control(L"STATIC", L"Point size:", SS_LEFT, 14, 50, 100, 20, hwnd, 0,
                    font);
        state->size = add_edit(hwnd, std::to_string(in.size), 0, 120, 48, 60, 24,
                               kFontSize, font);
        state->status = add_control(L"STATIC", L"", SS_LEFT, 14, 82, 380, 20,
                                    hwnd, kFontStatus, font);
        add_ok_cancel(hwnd, kFontOk, kFontCancel, 112, 394, font);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kFontOk || id == IDOK) {
            FontChoiceValues v;
            v.family = edit_text(state->family);
            v.size_text = edit_text(state->size);
            if (!collect_font(v, state->result)) {
                set_status_text(state->status, state->result.error);
                return 0;
            }
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kFontCancel || id == IDCANCEL) {
            state->result = FontChoiceResult{};
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result = FontChoiceResult{};
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_font_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = font_fallback_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeFontDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

inline FontChoiceResult show_font_fallback(HWND parent,
                                           const FontChoiceInput& input) {
    FontChoiceResult fallback;
    if (!ensure_font_class()) return fallback;
    FontState state;
    state.input = input;
    state.result = fallback;
    constexpr int cx = 408, cy = 154;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeFontDialog", L"Choose Font",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y, width,
        height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    run_modal(parent, dialog);
    return state.result;
}

}  // namespace detail

// ---------------------------------------------------------------------------
// show_* entry points (definitions)
// ---------------------------------------------------------------------------

inline BatchDialogResult show_batch_dialog(HWND parent,
                                           const BatchDialogInput& input) {
    BatchDialogResult fallback;
    if (!detail::ensure_batch_class()) return fallback;
    detail::BatchState state;
    state.input = input;
    state.result = fallback;
    constexpr int cx = 520, cy = 360;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeBatchDialog", L"Add batch download",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    detail::run_modal(parent, dialog);
    return state.result;
}

inline FilePropertiesResult show_file_properties_dialog(
        HWND parent, const FilePropertiesInput& input) {
    FilePropertiesResult fallback;
    if (!detail::ensure_file_properties_class()) return fallback;
    detail::FilePropertiesState state;
    state.input = input;
    state.result = fallback;
    constexpr int cx = 608;
    const int cy = file_properties_dialog_height(input);
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeFilePropertiesDialog",
        L"File Properties",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    detail::run_modal(parent, dialog);
    return state.result;
}

// Modeless progress window: creates (or re-shows/lifts) the window for
// `window` and renders input.initial without running a message loop.
// The parent is NOT disabled and WM_QUIT is NOT consumed -- the window
// lives alongside the main window exactly like the Tk Toplevel, and
// main.cpp keeps calling refresh_progress_window() per tick.
inline bool show_progress_dialog(HWND parent, ProgressWindow& window,
                                 const ProgressDialogInput& input) {
    detail::init_common_controls();
    if (!detail::ensure_progress_class() || !detail::ensure_segment_bar_class())
        return false;
    window.input = input;
    const bool details_changed = window.presenter.details != input.details_visible;
    window.presenter.details = input.details_visible;
    if (window.hwnd && IsWindow(window.hwnd)) {
        if (details_changed) detail::progress_apply_details_visibility(&window);
        window.visible = true;
        ui_dialogs::detail::activate_owned_window(window.hwnd);
        return refresh_progress_window(window, input.initial);
    }
    const SIZE size = detail::progress_outer_size(input.details_visible, dpi_for_window(parent));
    int x = 0, y = 0;
    detail::centered_position(parent, size.cx, size.cy, x, y);
    // WS_EX_APPWINDOW gives the modeless progress window its own taskbar
    // button. No owner: an owned window is always kept above its owner, which
    // is exactly what made it sit over the main GUI even when maximized.
    HWND dialog = CreateWindowExW(
        WS_EX_APPWINDOW, L"MyDMNativeProgressDialog", L"Download status",
        detail::kProgressStyle, x, y, size.cx, size.cy, nullptr, nullptr,
        GetModuleHandleW(nullptr), &window);
    if (!dialog) return false;
    // Never let a stale topmost bit keep it over the main GUI.
    SetWindowPos(dialog, HWND_NOTOPMOST, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    window.hwnd = dialog;
    detail::progress_apply_details_visibility(&window);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    window.visible = true;
    ui_dialogs::detail::activate_owned_window(dialog);
    return refresh_progress_window(window, input.initial);
}

// Feed one tick. Writes controls only when the presenter view changed
// (signature dedup), rebuilds the slot ListView only then, and posts a
// close when the finished state has been rendered (main.py:962-966).
inline bool refresh_progress_window(ProgressWindow& window,
                                    const ProgressSnapshot& snapshot) {
    if (!window.hwnd || !IsWindow(window.hwnd)) return false;
    int bar_width = 700;
    if (window.segment_bar && IsWindow(window.segment_bar)) {
        RECT rect{};
        if (GetClientRect(window.segment_bar, &rect) && rect.right > 2)
            bar_width = static_cast<int>(rect.right - 2);
    }
    ProgressView view = build_progress_view(window.presenter, snapshot,
                                            bar_width);
    bool changed = view.changed;
    window.last_view = view;
    window.span_width = bar_width;
    if (!changed && !window.presenter.last_signature.empty()) {
        // Still honour a finished snapshot rendered on an earlier tick.
        if (!view.finished) return true;
    }
    SetWindowTextW(window.hwnd, detail::to_wide(view.title).c_str());
    detail::progress_write_text(window.url_edit, view.url);
    detail::progress_write_text(window.status_value, view.status_text);
    detail::progress_write_text(window.size_value, view.size_text);
    detail::progress_write_text(window.done_value, view.downloaded_text);
    detail::progress_write_text(window.rate_value, view.rate_text);
    // Speed Limiter tab: rate always follows the snapshot; the checkbox and
    // the KB/s edit only from snapshots too (the edit never while focused,
    // so typing is not fought).
    detail::progress_write_text(window.speed_rate_value, view.speed_rate_text);
    if (window.speed_use_check) {
        bool checked = SendMessageW(window.speed_use_check, BM_GETCHECK, 0, 0)
                       == BST_CHECKED;
        if (checked != view.speed_limiter_checked) {
            SendMessageW(window.speed_use_check, BM_SETCHECK,
                         view.speed_limiter_checked ? BST_CHECKED
                                                    : BST_UNCHECKED, 0);
            detail::progress_enable_speed_controls(
                &window, view.speed_limiter_checked);
        }
    }
    if (window.speed_limit_edit && GetFocus() != window.speed_limit_edit)
        detail::progress_write_text(window.speed_limit_edit,
                                    view.speed_limit_text);
    // "Options on completion" tab: the Save To field is read-only, the
    // checkbox/combo states only follow snapshots and never while focused.
    detail::progress_write_text(window.options_save_edit, view.save_path_text);
    detail::progress_check_button(window.options_show_check,
                                  view.show_dialog_checked);
    detail::progress_check_button(window.options_exit_check,
                                  view.exit_app_checked);
    detail::progress_check_button(window.options_power_check,
                                  view.power_action !=
                                      completion_actions::PowerAction::none);
    detail::progress_select_power(window.options_power_combo,
                                  view.power_action);
    detail::progress_check_button(window.options_force_check,
                                  view.force_checked);
    window.completion_open_file = detail::to_wide(view.completion_open_file);
    detail::progress_enable_completion_controls(&window);
    detail::progress_write_text(window.eta_value, view.eta_text);
    detail::progress_write_text(window.resume_value, view.resume_text);
    if (window.bar && IsWindow(window.bar)) {
        long pos = static_cast<long>(view.pct_value * 100.0);
        if (pos < 0) pos = 0;
        if (pos > 10000) pos = 10000;
        SendMessageW(window.bar, PBM_SETPOS, static_cast<WPARAM>(pos), 0);
    }
    if (window.pause_button && IsWindow(window.pause_button)) {
        detail::progress_write_text(window.pause_button, view.pause_button_text);
        EnableWindow(window.pause_button, view.pause_enabled ? TRUE : FALSE);
    }
    detail::progress_write_text(window.threads_label, view.threads_label);
    detail::progress_rebuild_slot_rows(&window, view);
    if (window.segment_bar && IsWindow(window.segment_bar))
        InvalidateRect(window.segment_bar, nullptr, TRUE);
    if (view.finished)
        PostMessageW(window.hwnd, WM_CLOSE, 0, 0);  // hides, like withdraw
    return true;
}

inline void close_progress_window(ProgressWindow& window) {
    if (window.hwnd && IsWindow(window.hwnd)) DestroyWindow(window.hwnd);
    window.hwnd = nullptr;
    window.visible = false;
}

inline ColumnsDialogResult show_columns_dialog(HWND parent,
                                               const ColumnsDialogInput& input) {
    ColumnsDialogResult fallback;
    if (!detail::ensure_columns_class()) return fallback;
    detail::ColumnsState state;
    state.input = input;
    state.result = fallback;
    constexpr int cx = 448, cy = 360;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeColumnsDialog", L"Customize columns",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    detail::run_modal(parent, dialog);
    return state.result;
}

inline ToolbarDialogResult show_toolbar_dialog(HWND parent,
                                               const ToolbarDialogInput& input) {
    ToolbarDialogResult fallback;
    if (!detail::ensure_toolbar_class()) return fallback;
    detail::ToolbarState state;
    state.input = input;
    state.result = fallback;
    constexpr int cx = 394, cy = 444;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeToolbarDialog", L"Customize toolbar",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    detail::run_modal(parent, dialog);
    return state.result;
}

inline CategoryDialogResult show_category_dialog(HWND parent,
                                                 const CategoryDialogInput& input) {
    CategoryDialogResult fallback;
    if (!detail::ensure_category_class()) return fallback;
    detail::CategoryState state;
    state.input = input;
    state.result = fallback;
    constexpr int cx = 448, cy = 184;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeCategoryDialog", L"Category Properties",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    detail::run_modal(parent, dialog);
    return state.result;
}

// Modeless topmost drop target. main.cpp integration: keep one
// DropTargetWindow; show_drop_target() shows it (or lifts the existing
// one), and main.cpp polls window.model.submitted_urls after the window
// is destroyed (Add downloads) -- or observes submission via its own
// tick -- then enqueues each url immediately like _collect_drop_target.
// For OS drag-and-drop main.cpp must additionally: call
// DragAcceptFiles(main_window, TRUE) at startup, handle WM_DROPFILES
// with DragQueryFileW (HDROP) accepting dropped text files / .url files
// / path strings, extract http(s) lines from their contents, and feed
// them through the same immediate-enqueue path; on WM_DESTROY call
// DragAcceptFiles(hwnd, FALSE) + DragFinish(hdrop).
inline bool show_drop_target(HWND parent, DropTargetWindow& window,
                             const DropTargetInput& input) {
    if (!detail::ensure_drop_target_class()) return false;
    if (window.hwnd && IsWindow(window.hwnd)) {
        // Python singleton: lift the existing target (main.py:3520-3522).
        window.model.visible = true;
        ShowWindow(window.hwnd, SW_SHOW);
        SetForegroundWindow(window.hwnd);
        HWND text = GetDlgItem(window.hwnd, detail::kDropText);
        if (text) SetFocus(text);
        return true;
    }
    drop_target_open_model(window.model, input.initial_text);
    constexpr int cx = 420, cy = 204;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_DLGMODALFRAME, L"MyDMNativeDropTarget",
        L"MyDM drop target",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &window);
    if (!dialog) {
        drop_target_discard_model(window.model);
        return false;
    }
    window.hwnd = dialog;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    ShowWindow(dialog, SW_SHOW);
    SetForegroundWindow(dialog);
    return true;
}

inline bool show_help_topic(HWND parent, const HelpTopic& topic) {
    if (!detail::ensure_help_class()) return false;
    detail::HelpState state;
    state.topic = topic;
    constexpr int cx = 520, cy = 264;
    const int width = px_for(parent, cx), height = px_for(parent, cy);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeHelpDialog",
        detail::to_wide(topic.title).c_str(),
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return false;
    dialog_layout::fit(dialog, parent, cx, cy);
    native_theme_controls::apply(dialog,
        native_theme_controls::current_dark(parent));
    detail::run_modal(parent, dialog);
    return true;
}

inline bool show_help_topic(HWND parent, HelpTopicId id) {
    return show_help_topic(parent, help_topic(id));
}

// Primary path: the system CHOOSEFONTW dialog seeded from the Python
// defaults. A plain cancel (no extended error) returns accepted=false;
// an initialization failure falls back to a custom modal dialog with
// the Python FontDialog fields and its 6..32 size rule.
inline FontChoiceResult show_font_dialog(HWND parent,
                                         const FontChoiceInput& input) {
    FontChoiceResult fallback;
    FontChoiceInput wanted = normalized_font_input(input);
    HDC screen = GetDC(nullptr);
    int dpi = screen ? GetDeviceCaps(screen, LOGPIXELSY) : 96;
    if (screen) ReleaseDC(nullptr, screen);
    LOGFONTW logfont{};
    logfont.lfHeight = font_point_to_logfont_height(wanted.size, dpi);
    logfont.lfCharSet = DEFAULT_CHARSET;
    std::wstring face = detail::to_wide(wanted.family);
    size_t copy = std::min(face.size(), static_cast<size_t>(LF_FACESIZE - 1));
    for (size_t i = 0; i < copy; ++i) logfont.lfFaceName[i] = face[i];
    CHOOSEFONTW chooser{};
    chooser.lStructSize = sizeof(chooser);
    chooser.hwndOwner = parent;
    chooser.lpLogFont = &logfont;
    chooser.Flags = CF_SCREENFONTS | CF_INITTOLOGFONTSTRUCT | CF_EFFECTS;
    if (ChooseFontW(&chooser)) {
        FontChoiceResult r;
        r.accepted = true;
        r.family = detail::to_utf8(logfont.lfFaceName);
        if (r.family.empty()) r.family = wanted.family;
        int points = logfont_height_to_point(static_cast<int>(logfont.lfHeight), dpi);
        r.size = points < 6 || points > 32 ? wanted.size : points;
        return r;
    }
    if (CommDlgExtendedError() != 0)
        return detail::show_font_fallback(parent, wanted);
    return fallback;  // user cancelled the system dialog
}

}  // namespace ui_dialogs2
