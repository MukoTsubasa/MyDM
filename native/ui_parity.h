#pragma once

// Pure dialog/decision models for the P0 UI-parity gaps (capture File Info
// prompt, duplicate dialog, Options validation). No Win32, no file I/O, no
// network, no registry and no persistence live here: callers supply observed
// facts (existing rows, a normalized capture, resolved destination folder,
// raw settings values) and this header only decides what a future native
// dialog should show, which fields it may edit, and which settings values are
// safe to persist. Open integration work is tracked in native/UI_PARITY.md.
//
// Python behaviours mirrored (live code wins; line refs are to that code):
//  * Duplicate: App._check_duplicate (app/main.py:2848-2882) and
//    DuplicateDialog (app/main.py:518-553). Prompt ONLY for an in-list clash
//    (same normalized destination dir + same filename, case-insensitive);
//    a file that exists only on disk is auto-numbered with no prompt.
//    Choices: Cancel -> abort, "Use numbered name" -> unique_path number,
//    Overwrite -> remove ALL matching tasks, delete the on-disk target if
//    present, keep the original filename. Status (completed/active) does
//    not change any of this in Python; it is exposed here only so a dialog
//    can warn accurately.
//  * Capture prompt: App.show_file_info (app/main.py:2884-2936) and
//    FileInfoDialog (app/main.py:332-515), fed only by the explicit
//    in-page "Download this video" /file-info request (extension
//    background.js showFileInfo) or by a rejected manual refresh offer
//    (_separate_refresh_capture, app/main.py:3154-3162). Observed browser
//    takeovers, manual context-menu enqueues, bulk and HLS media all go
//    through IPCServer._add_capture (/enqueue, /media, app/ipc.py:221-251)
//    and are added immediately with no File Info prompt, regardless of the
//    show_file_info setting and regardless of observed/manual flags.
//    show_file_info=False bypasses the dialog on the /file-info path only:
//    filename falls back to filename_from_url and the action is "start".
//    The dialog always probes size (Range bytes=0-0); unknown size never
//    changes the prompt decision. _finish (app/main.py:501-515) takes the
//    URL/referer/source/cookies from the original data (never from dialog
//    entries) and the queue is "Default" unless the queue panel is shown.
//  * Options: OptionsDialog._ok (app/dialogs.py:353-396, threads clamp
//    1..32, speed KB/s clamped >=0 then *1024, both folders non-empty or
//    the OK is refused, _parse_hosts clamps per-host 1..32 and skips bad
//    lines), ConfigStore.validate (app/config_store.py:99-144, threads
//    default 8 clamp 1..32, max_concurrent default 3, global_speed >=0,
//    theme dark/light else dark, progress_view normal/minimized/none
//    else normal), load_config folder fallbacks (app/main.py:178-183) and
//    settings() re-apply (app/main.py:3309-3344; effective global speed is
//    0 while the limiter is off). Native-only stricter bounds are flagged
//    where used: max_concurrent 1..8 (native/main.cpp startup clamp and
//    concurrency menu; Python allows 1..16), proxy host/port must parse
//    (Python passes the string straight to urllib), manual UA is clipped
//    to the 2048-char replay limit in app/capture.py safe_headers, and
//    categories must be the JSON array shape the native router reads
//    (native/main.cpp category routing) rather than the Python persisted
//    {name:{folder,extensions}} dict (app/main.py:1191-1216).

#include "json.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace ui_parity {

// ---------------------------------------------------------------------------
// Small pure string helpers
// ---------------------------------------------------------------------------

inline std::string lower_ascii(std::string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return s;
}
inline std::string trim(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}
inline bool has_control(const std::string& s) {
    for (unsigned char c : s)
        if (c < 32 || c == 127) return true;
    return false;
}
inline std::string strip_controls(const std::string& s) {
    std::string out;
    for (unsigned char c : s)
        if (c >= 32 && c != 127) out.push_back(char(c));
    return out;
}
// Clip to at most `limit` UTF-8 code points (Python limits are characters).
inline std::string clip_utf8(const std::string& s, size_t limit) {
    size_t i = 0, count = 0;
    while (i < s.size() && count < limit) {
        unsigned char c = static_cast<unsigned char>(s[i]);
        size_t n = c < 0x80 ? 1 : c >= 0xF0 && c <= 0xF4 ? 4 :
                   c >= 0xE0 && c <= 0xEF ? 3 : c >= 0xC2 && c <= 0xDF ? 2 : 1;
        if (i + n > s.size()) break;
        i += n;
        ++count;
    }
    return s.substr(0, i);
}
inline std::string basename_of(const std::string& path) {
    size_t pos = path.find_last_of("/\\");
    return pos == std::string::npos ? path : path.substr(pos + 1);
}
inline std::string dirname_of(const std::string& path) {
    size_t pos = path.find_last_of("/\\");
    return pos == std::string::npos ? "" : path.substr(0, pos);
}
inline char preferred_sep(const std::string& dir) {
    return dir.find('\\') != std::string::npos ? '\\' : '/';
}
inline std::string join_path(const std::string& dir, const std::string& name) {
    if (dir.empty()) return name;
    char sep = preferred_sep(dir);
    if (dir.back() == '/' || dir.back() == '\\')
        return dir + name;
    return dir + sep + name;
}
// Lexical normcase/normpath key, mirroring the comparison in
// _check_duplicate (os.path.normcase(os.path.normpath(...)) equality):
// separators unified, ASCII case folded, duplicate separators and "."
// segments collapsed, trailing separator dropped. ".." segments are kept
// (normpath would resolve them against real parents; callers pass already
// resolved destination dirs, and keeping them is the conservative choice).
inline std::string normalize_path_key(const std::string& raw) {
    std::string s = lower_ascii(trim(raw));
    for (char& c : s)
        if (c == '\\') c = '/';
    std::string out;
    size_t pos = 0;
    bool rooted = !s.empty() && s[0] == '/';
    while (pos <= s.size()) {
        size_t slash = s.find('/', pos);
        std::string seg = s.substr(pos, slash == std::string::npos
                                            ? slash : slash - pos);
        if (!seg.empty() && seg != ".") {
            if (!out.empty()) out += '/';
            out += seg;
        }
        if (slash == std::string::npos) break;
        pos = slash + 1;
    }
    if (rooted && out.empty()) return "/";
    return out;
}
// Python url.rstrip('/') comparison used for same_url in _check_duplicate:
// trailing slashes only, case preserved.
inline std::string url_compare_key(const std::string& url) {
    size_t end = url.size();
    while (end > 0 && url[end - 1] == '/') --end;
    return url.substr(0, end);
}
// app/capture.py clean_filename, plus '/' rejected (as in
// capture_parity::filename) so a suggested name can never select a path.
inline std::string sanitize_filename(const std::string& raw) {
    std::string out;
    for (unsigned char c : raw) {
        if (c < 32 || c == 127 || c == '<' || c == '>' || c == ':' ||
            c == '"' || c == '\\' || c == '|' || c == '?' || c == '*' ||
            c == '/')
            out.push_back('_');
        else
            out.push_back(char(c));
    }
    out = clip_utf8(trim(out), 180);
    if (out == "." || out == "..") return "";
    return out;
}
// Approximation of core/utils.py filename_from_url for the empty-filename
// fallbacks: last path segment (query/fragment dropped), sanitized, else
// "download". Callers that already ran capture normalization normally pass
// a filename and never reach this.
inline std::string filename_from_url(const std::string& url) {
    std::string path = url.substr(0, url.find_first_of("?#"));
    while (!path.empty() && path.back() == '/') path.pop_back();
    std::string name = sanitize_filename(basename_of(path));
    return name.empty() ? "download" : name;
}
// core/utils.py split_extension: multi-part suffixes first
// (.tar.gz/.tar.bz2/.tar.xz/.tar.zst, also .tar/.zip/.rar/.7z per
// _KNOWN_EXT), otherwise the last-dot extension (os.path.splitext-like,
// where a leading dot is not an extension).
inline std::pair<std::string, std::string> split_extension_name(
        const std::string& filename) {
    static const char* multi[] = {".tar.gz", ".tar.bz2", ".tar.xz",
                                  ".tar.zst", ".tar", ".zip", ".rar", ".7z"};
    std::string low = lower_ascii(filename);
    for (const char* suf : multi) {
        std::string s(suf);
        if (low.size() > s.size() &&
            low.compare(low.size() - s.size(), s.size(), s) == 0)
            return {filename.substr(0, filename.size() - s.size()),
                    filename.substr(filename.size() - s.size())};
    }
    size_t dot = filename.find_last_of('.');
    if (dot == std::string::npos || dot == 0) return {filename, ""};
    return {filename.substr(0, dot), filename.substr(dot)};
}
// core/utils.py unique_path numbering: " (1)", " (2)", ... before the
// extension, first candidate whose full path key is not taken. The caller
// supplies every taken path (in-list paths joined to dest_dir, plus any
// on-disk paths the caller has probed); this header never touches disk.
inline std::string numbered_filename(
        const std::string& filename, const std::string& dest_dir,
        const std::set<std::string>& taken_path_keys) {
    auto path_key = [&](const std::string& name) {
        return normalize_path_key(join_path(dest_dir, name));
    };
    if (taken_path_keys.count(path_key(filename)) == 0) return filename;
    auto parts = split_extension_name(filename);
    for (int i = 1; i < 10000; ++i) {
        std::string candidate = parts.first + " (" + std::to_string(i) + ")" +
                                parts.second;
        if (taken_path_keys.count(path_key(candidate)) == 0) return candidate;
    }
    return "";
}
inline bool valid_http_url(const std::string& raw) {
    // app/capture.py http_url: absolute http(s) with a non-empty authority,
    // no whitespace/control/backslash. Userinfo is rejected (native
    // capture_parity::parse_url does the same).
    std::string s = trim(raw);
    if (s.empty() || s.find_first_of(" \t\r\n\\") != std::string::npos ||
        has_control(s))
        return false;
    std::string low = lower_ascii(s);
    size_t begin = 0;
    if (low.rfind("https://", 0) == 0) begin = 8;
    else if (low.rfind("http://", 0) == 0) begin = 7;
    else return false;
    size_t end = s.find_first_of("/?#", begin);
    if (end == std::string::npos) end = s.size();
    std::string authority = s.substr(begin, end - begin);
    if (authority.empty() || authority.find('@') != std::string::npos)
        return false;
    std::string host = authority;
    if (!host.empty() && host.front() == '[') {
        size_t close = host.find(']');
        if (close == std::string::npos || close == 1) return false;
        host = host.substr(1, close - 1);
        if (host.find(':') == std::string::npos) return false;
    } else {
        size_t colon = host.find(':');
        if (colon != std::string::npos) {
            if (host.find(':', colon + 1) != std::string::npos) return false;
            std::string port = host.substr(colon + 1);
            host = host.substr(0, colon);
            if (port.empty() || port.size() > 5) return false;
            long n = 0;
            for (char c : port) {
                if (c < '0' || c > '9') return false;
                n = n * 10 + (c - '0');
            }
            if (n < 1 || n > 65535) return false;
        }
        if (host.empty() || host.front() == '.' || host.back() == '.')
            return false;
    }
    return true;
}

// ---------------------------------------------------------------------------
// Duplicate decision (app/main.py _check_duplicate / DuplicateDialog)
// ---------------------------------------------------------------------------

enum class DuplicateKind {
    none,               // direct proceed, original filename
    in_list_duplicate,  // prompt required (Cancel/numbered/overwrite)
    on_disk_conflict,   // no prompt; auto-number (Python unique_path)
};
enum class DuplicatePromptKind { none, same_url, same_name };

struct ExistingDownload {
    std::int64_t id = 0;
    std::string url;
    std::string filename;
    std::string path;       // full path when known; dest_dir derived if empty
    std::string dest_dir;   // explicit destination dir (task.dest_dir)
    std::string status;     // informative only; Python ignores it here
    std::string source_url; // dialog "Source" prefers this over url
    std::int64_t total_size = 0;
};
struct DuplicateCandidate {
    std::string url;
    std::string filename;   // already resolved (caller applied fallbacks)
    std::string dest_dir;   // destination dir; derived from path if empty
    std::string path;       // optional explicit target path
};

struct DuplicateDecision {
    DuplicateKind kind = DuplicateKind::none;
    DuplicatePromptKind prompt_kind = DuplicatePromptKind::none;
    bool prompt_required = false;
    bool same_url = false;
    std::string candidate_filename;
    std::string dest_dir;
    std::string target_path;
    bool target_exists_on_disk = false;
    std::vector<ExistingDownload> matches;  // in rows order (Python matches[0] first)
    std::vector<std::int64_t> match_ids;
    bool has_completed_match = false;
    bool has_active_match = false;  // downloading/queued/probing
    // DuplicateDialog display rows from matches[0] (app/main.py:534-535):
    std::string display_name;
    std::string display_source;  // source_url or url
    std::int64_t display_size = 0;
    // First free numbered name (" (1)", ...). For kind none this is the
    // original filename; empty only if numbering was exhausted.
    std::string suggested_numbered_filename;
};

inline bool status_is_active(const std::string& status) {
    std::string s = lower_ascii(trim(status));
    return s == "downloading" || s == "queued" || s == "probing";
}

// Classify a candidate exactly as _check_duplicate does:
//  * in-list match: normalized dest-dir equality (row dest_dir, else the
//    dirname of its path) AND filename equality case-insensitively;
//  * same_url: any match whose URL equals the candidate URL after
//    rstrip('/') on both sides (only considered when candidate url is
//    non-empty, mirroring the generator condition in Python);
//  * otherwise, if the caller reports the target exists on disk, the
//    result is on_disk_conflict (auto-number, no prompt).
// `extra_taken_paths` must carry any on-disk numbered candidates the
// caller probed (Python unique_path checks the disk per candidate) plus
// any other paths that must not be handed out; in-list numbered names
// also avoid every row's join(dest_dir, filename) key, mirroring the
// `known` set built in the numbered branch.
inline DuplicateDecision classify_duplicate(
        const std::vector<ExistingDownload>& rows,
        const DuplicateCandidate& candidate,
        bool target_exists_on_disk,
        const std::vector<std::string>& extra_taken_paths = {}) {
    DuplicateDecision d;
    d.candidate_filename = candidate.filename;
    d.dest_dir = !candidate.dest_dir.empty()
                     ? candidate.dest_dir
                     : dirname_of(candidate.path);
    d.target_path = !candidate.path.empty()
                        ? candidate.path
                        : join_path(d.dest_dir, candidate.filename);
    d.target_exists_on_disk = target_exists_on_disk;

    std::string cand_dir_key = normalize_path_key(d.dest_dir);
    std::string cand_name = lower_ascii(candidate.filename);
    for (const ExistingDownload& row : rows) {
        std::string row_dir =
            !row.dest_dir.empty() ? row.dest_dir : dirname_of(row.path);
        if (normalize_path_key(row_dir) == cand_dir_key &&
            lower_ascii(row.filename) == cand_name)
            d.matches.push_back(row);
    }

    std::set<std::string> taken;
    for (const ExistingDownload& row : rows) {
        taken.insert(normalize_path_key(join_path(d.dest_dir, row.filename)));
        if (!row.path.empty()) taken.insert(normalize_path_key(row.path));
    }
    for (const std::string& p : extra_taken_paths)
        taken.insert(normalize_path_key(p));
    if (target_exists_on_disk)
        taken.insert(normalize_path_key(d.target_path));

    if (!d.matches.empty()) {
        d.kind = DuplicateKind::in_list_duplicate;
        d.prompt_required = true;
        std::string cand_url = url_compare_key(candidate.url);
        if (!candidate.url.empty()) {
            for (const ExistingDownload& m : d.matches) {
                if (url_compare_key(m.url) == cand_url && !cand_url.empty()) {
                    d.same_url = true;
                    break;
                }
            }
        }
        d.prompt_kind =
            d.same_url ? DuplicatePromptKind::same_url : DuplicatePromptKind::same_name;
        for (const ExistingDownload& m : d.matches) {
            d.match_ids.push_back(m.id);
            if (lower_ascii(trim(m.status)) == "completed")
                d.has_completed_match = true;
            if (status_is_active(m.status)) d.has_active_match = true;
        }
        const ExistingDownload& first = d.matches.front();
        d.display_name = first.filename;
        d.display_source = !first.source_url.empty() ? first.source_url : first.url;
        d.display_size = first.total_size;
        d.suggested_numbered_filename =
            numbered_filename(d.candidate_filename, d.dest_dir, taken);
        return d;
    }
    if (target_exists_on_disk) {
        d.kind = DuplicateKind::on_disk_conflict;
        d.suggested_numbered_filename =
            numbered_filename(d.candidate_filename, d.dest_dir, taken);
        return d;
    }
    d.kind = DuplicateKind::none;
    d.suggested_numbered_filename = d.candidate_filename;
    return d;
}

enum class DuplicateChoice { cancel, numbered, overwrite };
struct DuplicateOutcome {
    bool proceed = false;
    bool prompt_required = false;
    std::string final_filename;
    std::vector<std::int64_t> remove_ids;  // overwrite: ALL matches removed
    bool remove_on_disk_file = false;      // overwrite: delete target if present
};
// Apply a DuplicateDialog choice with _check_duplicate semantics.
// For kind none/on_disk_conflict no prompt happens in Python, so `choice`
// is ignored: proceed as-is / proceed with the auto-numbered name.
inline DuplicateOutcome apply_duplicate_choice(const DuplicateDecision& d,
                                               DuplicateChoice choice) {
    DuplicateOutcome o;
    o.prompt_required = d.prompt_required;
    if (d.kind == DuplicateKind::none) {
        o.proceed = true;
        o.final_filename = d.candidate_filename;
        return o;
    }
    if (d.kind == DuplicateKind::on_disk_conflict) {
        o.proceed = !d.suggested_numbered_filename.empty();
        o.final_filename = d.suggested_numbered_filename;
        return o;
    }
    switch (choice) {
        case DuplicateChoice::cancel:
            return o;  // Python returns None; caller aborts the add.
        case DuplicateChoice::overwrite:
            o.proceed = true;
            o.final_filename = d.candidate_filename;
            o.remove_ids = d.match_ids;
            o.remove_on_disk_file = d.target_exists_on_disk;
            return o;
        case DuplicateChoice::numbered:
            o.proceed = !d.suggested_numbered_filename.empty();
            o.final_filename = d.suggested_numbered_filename;
            return o;
    }
    return o;
}

// ---------------------------------------------------------------------------
// Capture prompt decision (show_file_info / FileInfoDialog / _add_capture)
// ---------------------------------------------------------------------------

// file_info: explicit in-page button (/file-info), native /enqueue captures
// (persist_capture_with_prompt), or a manual refresh-offer separation; only
// this channel can prompt.
// direct_enqueue: legacy pure-model channel for observed takeover, manual
// context-menu, bulk and HLS media -- always auto-accepted by the model.
// Native /media and /batch remain silent direct enqueues.
enum class CaptureChannel { file_info, direct_enqueue };
enum class CapturePromptAction { prompt_required, auto_accept_start, auto_reject };
enum class CaptureRejectReason {
    none,
    invalid_url,
    unsupported_manifest,  // native engine capability (see manifests_supported)
    policy_blocked,        // caller-supplied capture_allowed verdict
};
enum class CaptureRoute {
    prompt_file_info,
    bypass_auto_start,
    direct_enqueue_auto,
    rejected,
};

struct CaptureForPrompt {
    std::string url;
    std::string filename;      // normalized; may be empty (fallbacks apply)
    std::string source_url;    // page/initiator URL (source_url or referer later)
    std::string referer;
    std::string description;   // explicit; tab_title used only on direct path
    std::string tab_title;
    std::string category;      // caller-supplied; "", "General" = infer
    std::string queue;         // caller-supplied; default "Default"
    std::string mime_type;
    bool has_file_size = false;
    std::int64_t file_size = 0;
    bool observed = false;     // recorded; never routes to the prompt by itself
    bool manual = false;       // recorded; never routes to the prompt by itself
    bool has_manifest = false; // normalized manifestBody non-empty (#EXTM3U)
    std::map<std::string, std::string> request_headers;  // re-filtered here
    bool has_dedicated_cookies = false;  // value stays caller-side, never here
    bool policy_allowed = true;          // core/policy allowed() verdict
};

struct CapturePromptSettings {
    bool show_file_info = true;    // Options "Show Download File Info dialog"
    bool show_queue_panel = false; // queue combobox exists only when true
    // Mirrors native/main.cpp normalize_capture allow_manifest=false: the
    // preview engine rejects stream manifests. Python handles manifests on
    // the media path instead; set true only when the engine supports them.
    bool manifests_supported = false;
    std::string download_dir;
};

// The sanitized field set a prompt may edit, plus carried non-editable
// facts. Credentials are absent by construction: dedicated cookies are
// represented only by has_dedicated_cookies, and Cookie/Authorization/
// Proxy-Authorization can never enter safe_headers.
struct PromptFields {
    std::string url;             // display; result URL is always the original
    bool url_editable = false;
    std::string filename;        // initial editable name (Save As basename)
    std::string dest_path;       // initial editable Save As path
    std::string category;        // editable combobox
    std::string queue;           // editable only when queue_editable
    bool queue_editable = false;
    std::string description;     // editable, stripped on accept
    bool remember_editable = false;  // "Remember path for this category"
    std::map<std::string, std::string> safe_headers;
    std::string referer_to_replay;     // added as Referer header on accept
    std::string source_url_to_store;   // source_url or referer (engine.add)
    bool has_dedicated_cookies = false;
    bool probe_size_on_prompt = false; // FileInfoDialog always probes
    bool size_known = false;
    std::int64_t supplied_file_size = 0;
};

struct CapturePromptDecision {
    CapturePromptAction action = CapturePromptAction::auto_reject;
    CaptureRejectReason reason = CaptureRejectReason::invalid_url;
    CaptureRoute route = CaptureRoute::rejected;
    PromptFields fields;
    bool prompt_required() const {
        return action == CapturePromptAction::prompt_required;
    }
    bool auto_accepted() const {
        return action == CapturePromptAction::auto_accept_start;
    }
};

// app/capture.py SAFE_HEADERS list. Values are clipped to 2048 chars as in
// safe_headers(); values containing CR/LF are dropped (header injection;
// capture_parity::safe_headers does the same). Keys are lowercased.
inline bool prompt_safe_header_name(const std::string& name) {
    static const char* names[] = {
        "accept", "accept-language", "accept-encoding", "user-agent",
        "referer", "origin", "content-type", "x-requested-with",
        "x-forwarded-for", "sec-fetch-site", "sec-fetch-mode",
        "sec-fetch-dest", "sec-ch-ua", "sec-ch-ua-mobile",
        "sec-ch-ua-platform", "upgrade-insecure-requests", "cache-control",
        "pragma"};
    std::string key = lower_ascii(trim(name));
    if (key == "cookie" || key == "authorization" ||
        key == "proxy-authorization")
        return false;
    for (const char* n : names)
        if (key == n) return true;
    return false;
}
inline std::map<std::string, std::string> sanitized_prompt_headers(
        const std::map<std::string, std::string>& headers) {
    std::map<std::string, std::string> out;
    for (const auto& entry : headers) {
        std::string key = lower_ascii(trim(entry.first));
        if (!prompt_safe_header_name(key)) continue;
        if (entry.second.find_first_of("\r\n") != std::string::npos ||
            entry.second.find('\0') != std::string::npos)
            continue;
        out[key] = clip_utf8(entry.second, 2048);
    }
    return out;
}
// native/main.cpp manifest gate: manifestBody present, mpegurl/dash mime,
// or a .m3u8/.mpd URL path (case-insensitive, query/fragment ignored).
inline bool capture_is_stream_manifest(const CaptureForPrompt& c) {
    if (c.has_manifest) return true;
    std::string mime = lower_ascii(c.mime_type);
    if (mime.find("mpegurl") != std::string::npos ||
        mime.find("dash+xml") != std::string::npos)
        return true;
    std::string path = lower_ascii(
        c.url.substr(0, c.url.find_first_of("?#")));
    auto ends = [&](const char* suf) {
        std::string s(suf);
        return path.size() >= s.size() &&
               path.compare(path.size() - s.size(), s.size(), s) == 0;
    };
    return ends(".m3u8") || ends(".mpd");
}
inline std::string map_archives_category(std::string category) {
    // core/downloader.py destination_for renames Archives -> Compressed.
    return lower_ascii(trim(category)) == "archives" ? "Compressed" : category;
}

// Decide prompt vs auto-accept vs auto-reject for one normalized capture.
// `resolved_dest_dir` is the engine destination_for folder and
// `inferred_category` its routed category; both are caller facts (the
// folder may reflect remembered category paths / custom rules the pure
// model cannot see). When resolved_dest_dir is empty, settings.download_dir
// is used. File size, observed and manual never change the outcome; they
// are carried into PromptFields for display/routing transparency.
inline CapturePromptDecision decide_capture_prompt(
        const CaptureForPrompt& c, const CapturePromptSettings& settings,
        CaptureChannel channel, const std::string& resolved_dest_dir = "",
        const std::string& inferred_category = "") {
    CapturePromptDecision d;
    auto reject = [&](CaptureRejectReason r) {
        d.action = CapturePromptAction::auto_reject;
        d.reason = r;
        d.route = CaptureRoute::rejected;
        return d;
    };
    if (!valid_http_url(c.url)) return reject(CaptureRejectReason::invalid_url);
    if (!c.policy_allowed) return reject(CaptureRejectReason::policy_blocked);
    if (!settings.manifests_supported && capture_is_stream_manifest(c))
        return reject(CaptureRejectReason::unsupported_manifest);

    bool prompt = channel == CaptureChannel::file_info && settings.show_file_info;
    d.action = prompt ? CapturePromptAction::prompt_required
                      : CapturePromptAction::auto_accept_start;
    d.reason = CaptureRejectReason::none;
    d.route = prompt ? CaptureRoute::prompt_file_info
                     : (channel == CaptureChannel::file_info
                            ? CaptureRoute::bypass_auto_start
                            : CaptureRoute::direct_enqueue_auto);

    PromptFields& f = d.fields;
    f.url = c.url;
    f.url_editable = false;
    // Filename fallbacks differ by path in Python (see header comment):
    // the dialog defaults an empty name to "download.mp4", while the
    // bypass/direct paths resolve filename_from_url (engine.add may still
    // refine from Content-Disposition; that stays caller-side).
    std::string clean = sanitize_filename(c.filename);
    if (prompt)
        f.filename = clean.empty() ? "download.mp4" : clean;
    else
        f.filename = clean.empty() ? filename_from_url(c.url) : clean;

    std::string folder = !resolved_dest_dir.empty() ? resolved_dest_dir
                                                    : settings.download_dir;
    f.dest_path = join_path(folder, f.filename);

    std::string supplied = trim(c.category);
    std::string inferred = trim(inferred_category);
    if (channel == CaptureChannel::direct_enqueue) {
        f.category = "General";  // IPCServer._add_capture hardcodes this
    } else if (prompt) {
        if (supplied.empty() || supplied == "General") {
            std::string inf = map_archives_category(inferred);
            f.category = (!inf.empty() && inf != "General")
                             ? inf
                             : (!trim(c.source_url).empty() ? "Video"
                                                            : "General");
        } else {
            f.category = supplied;
        }
    } else {  // bypass: destination_for(name, supplied or "General", url)
        if (supplied.empty() || supplied == "General")
            f.category =
                inferred.empty() ? "General" : map_archives_category(inferred);
        else
            f.category = map_archives_category(supplied);
    }

    if (prompt && settings.show_queue_panel) {
        f.queue = trim(c.queue).empty() ? "Default" : trim(c.queue);
        f.queue_editable = true;
    } else {
        f.queue = "Default";  // FileInfoDialog._finish / _add_capture
        f.queue_editable = false;
    }

    if (channel == CaptureChannel::direct_enqueue && c.description.empty())
        f.description = clip_utf8(c.tab_title, 200);  // _add_capture
    else
        f.description = c.description;
    f.remember_editable = prompt;

    f.safe_headers = sanitized_prompt_headers(c.request_headers);
    f.referer_to_replay = c.referer;
    f.source_url_to_store = !trim(c.source_url).empty() ? c.source_url : c.referer;
    f.has_dedicated_cookies = c.has_dedicated_cookies;
    f.probe_size_on_prompt = prompt;  // dialog probes even if size supplied
    f.size_known = c.has_file_size && c.file_size > 0;
    f.supplied_file_size = c.has_file_size ? c.file_size : 0;
    return d;
}

enum class CapturePromptChoice { start, later, cancel };
struct CaptureAcceptance {
    bool proceed = false;
    bool start_now = false;  // "start": resume this job only
    bool paused = false;     // "later": persist paused, do not start queue
    std::string final_filename;
    std::string dest_dir;
    std::string category;
    std::string queue;
    std::string description;
    std::map<std::string, std::string> headers_to_replay;  // safe + Referer
    std::string source_url_to_store;
    bool has_dedicated_cookies = false;  // caller adds the Cookie header itself
    bool remember_category_path = false;
};
// Apply a FileInfoDialog choice (app/main.py:2904-2936). `edited` is the
// dialog field set after user edits; passing decision.fields unchanged is
// the no-edit case. Cancel (or a missing result) drops the capture. For
// auto-accepted decisions the choice is forced to start, mirroring the
// bypass (action="start") and direct-enqueue paths. Edited filename comes
// from the Save As basename, falling back to the initial filename when
// blank (FileInfoDialog._finish); the dedicated Cookie value is never
// copied into headers_to_replay here -- the caller owns it.
inline CaptureAcceptance apply_capture_prompt_choice(
        const CapturePromptDecision& decision,
        CapturePromptChoice choice, const PromptFields& edited,
        bool remember_checked = false) {
    CaptureAcceptance a;
    if (decision.action == CapturePromptAction::auto_reject) return a;
    CapturePromptChoice effective =
        decision.action == CapturePromptAction::prompt_required
            ? choice
            : CapturePromptChoice::start;
    if (effective == CapturePromptChoice::cancel) return a;

    std::string name = sanitize_filename(basename_of(trim(edited.dest_path)));
    if (name.empty()) name = sanitize_filename(basename_of(trim(edited.filename)));
    if (name.empty()) name = decision.fields.filename;
    a.final_filename = name;
    std::string edited_dir = dirname_of(trim(edited.dest_path));
    a.dest_dir = !edited_dir.empty() ? edited_dir
                                    : dirname_of(decision.fields.dest_path);
    a.category = trim(edited.category).empty() ? decision.fields.category
                                               : trim(edited.category);
    a.queue = trim(edited.queue).empty() ? "Default" : trim(edited.queue);
    a.description = trim(edited.description);
    a.headers_to_replay = sanitized_prompt_headers(edited.safe_headers);
    if (!trim(decision.fields.referer_to_replay).empty())
        a.headers_to_replay["referer"] = decision.fields.referer_to_replay;
    a.source_url_to_store = decision.fields.source_url_to_store;
    a.has_dedicated_cookies = decision.fields.has_dedicated_cookies;
    a.remember_category_path =
        decision.action == CapturePromptAction::prompt_required &&
        remember_checked;
    a.proceed = true;
    a.start_now = effective == CapturePromptChoice::start;
    a.paused = effective == CapturePromptChoice::later;
    return a;
}

// ---------------------------------------------------------------------------
// Options validation (OptionsDialog._ok + ConfigStore.validate + native)
// ---------------------------------------------------------------------------

enum class OptionIssueCode {
    none,
    empty_download_dir,       // error; Options OK refuses (dialogs.py:362)
    empty_temp_dir,           // error only when temp_dir_required
    control_characters,       // error (path / user-agent / bypass)
    value_clamped,            // warning (threads, host threads, speed cap)
    speed_negative_clamped,   // warning (global speed floored at 0)
    invalid_proxy,            // error (host/scheme/userinfo/backslash)
    invalid_proxy_port,       // error (non-numeric or outside 1..65535)
    user_agent_too_long,      // warning (clipped to 2048)
    invalid_theme,            // warning (defaulted to dark)
    invalid_progress_view,    // warning (defaulted to normal)
    invalid_categories_json,  // error (unparseable or non-array root)
    category_entry_dropped,   // warning (bad entry/field, duplicate name)
    category_folder_unsafe,   // warning (absolute/../ folder -> category name)
    category_no_criteria,     // warning (native router skips such rules)
    host_thread_entry_dropped,  // warning
};
inline const char* option_issue_name(OptionIssueCode code) {
    switch (code) {
        case OptionIssueCode::none: return "none";
        case OptionIssueCode::empty_download_dir: return "empty_download_dir";
        case OptionIssueCode::empty_temp_dir: return "empty_temp_dir";
        case OptionIssueCode::control_characters: return "control_characters";
        case OptionIssueCode::value_clamped: return "value_clamped";
        case OptionIssueCode::speed_negative_clamped: return "speed_negative_clamped";
        case OptionIssueCode::invalid_proxy: return "invalid_proxy";
        case OptionIssueCode::invalid_proxy_port: return "invalid_proxy_port";
        case OptionIssueCode::user_agent_too_long: return "user_agent_too_long";
        case OptionIssueCode::invalid_theme: return "invalid_theme";
        case OptionIssueCode::invalid_progress_view: return "invalid_progress_view";
        case OptionIssueCode::invalid_categories_json: return "invalid_categories_json";
        case OptionIssueCode::category_entry_dropped: return "category_entry_dropped";
        case OptionIssueCode::category_folder_unsafe: return "category_folder_unsafe";
        case OptionIssueCode::category_no_criteria: return "category_no_criteria";
        case OptionIssueCode::host_thread_entry_dropped: return "host_thread_entry_dropped";
    }
    return "none";
}
struct OptionIssue {
    std::string field;
    OptionIssueCode code = OptionIssueCode::none;
    bool is_error = false;
    std::string message;
};

inline constexpr std::int64_t kMaxGlobalSpeedBytes = std::int64_t{1} << 30;
inline constexpr size_t kMaxUserAgentChars = 2048;

// OptionsDialog._parse_hosts verbatim semantics: one host=threads per line,
// lines without '=' skipped, non-numeric counts skipped, counts clamped
// 1..32, host trimmed (case preserved here; validate_options lowercases
// for native persistence to match host_thread_limit's pattern lowering).
inline std::map<std::string, std::int64_t> parse_host_threads_text(
        const std::string& text) {
    std::map<std::string, std::int64_t> hosts;
    size_t pos = 0;
    while (pos <= text.size()) {
        size_t nl = text.find('\n', pos);
        std::string line = text.substr(
            pos, nl == std::string::npos ? nl : nl - pos);
        size_t eq = line.find('=');
        if (eq != std::string::npos) {
            std::string host = trim(line.substr(0, eq));
            std::string number = trim(line.substr(eq + 1));
            char* end = nullptr;
            long long v = std::strtoll(number.c_str(), &end, 10);
            if (end && *end == '\0' && !number.empty())
                hosts[host] = std::max(1LL, std::min(32LL, v));
        }
        if (nl == std::string::npos) break;
        pos = nl + 1;
    }
    return hosts;
}
// dialogs.py:357 stores KB/s * 1024; the Connection tab displays
// round(bytes/1024) (dialogs.py:158-159, Python round-half-even).
inline std::int64_t global_speed_kb_to_bytes(std::int64_t kb) {
    if (kb <= 0) return 0;
    if (kb > kMaxGlobalSpeedBytes / 1024) return kMaxGlobalSpeedBytes;
    return kb * 1024;
}
inline std::int64_t global_speed_bytes_to_kb(std::int64_t bytes) {
    if (bytes <= 0) return 0;
    return static_cast<std::int64_t>(std::nearbyint(bytes / 1024.0));
}

struct OptionsInput {
    std::optional<std::int64_t> max_concurrent;  // native range 1..8
    std::optional<std::int64_t> threads;         // 1..32
    std::optional<std::int64_t> global_speed_bytes;  // >=0, 0 = unlimited
    bool speed_limiter_on = false;
    std::optional<std::map<std::string, std::int64_t>> host_threads;
    std::string download_dir;
    std::string temp_dir;
    bool temp_dir_required = true;  // Options OK semantics; native load: false
    std::string proxy_url;
    std::string proxy_bypass;
    std::string manual_user_agent;
    std::string theme;          // "dark"/"light"
    std::string progress_view;  // "normal"/"minimized"/"none"
    std::string categories_json;  // native JSON array text; "" = defaults
    bool show_file_info = true;
    bool show_completion_notification = true;
};

struct NormalizedCategory {
    std::string name;
    std::string folder;
    std::string extensions;  // space-joined, lowercased, dot-stripped
    std::string domains;
    std::string mime;
    std::optional<std::int64_t> min_size;
    std::optional<std::int64_t> max_size;
};

struct NormalizedOptions {
    std::int64_t max_concurrent = 3;
    std::int64_t threads = 8;
    std::int64_t global_speed_bytes = 0;
    std::int64_t effective_global_speed_bytes = 0;  // 0 while limiter off
    bool speed_limiter_on = false;
    std::map<std::string, std::int64_t> host_threads;
    std::string download_dir;
    std::string temp_dir;
    std::string proxy_url;
    std::string proxy_bypass;
    std::string manual_user_agent;
    std::string theme = "dark";
    std::string progress_view = "normal";
    std::vector<NormalizedCategory> categories;
    std::string categories_json;  // rebuilt array text; "" when none supplied
    bool show_file_info = true;
    bool show_completion_notification = true;
};

inline std::vector<std::string> split_tokens(const std::string& text) {
    std::vector<std::string> out;
    size_t pos = 0;
    while (pos < text.size()) {
        size_t start = text.find_first_not_of(" \t\r\n,;", pos);
        if (start == std::string::npos) break;
        size_t end = text.find_first_of(" \t\r\n,;", start);
        out.push_back(text.substr(start, end == std::string::npos
                                             ? end : end - start));
        pos = end == std::string::npos ? text.size() : end + 1;
    }
    return out;
}
inline bool folder_is_unsafe(const std::string& folder) {
    if (folder.empty()) return false;
    if (folder.front() == '/' || folder.front() == '\\') return true;
    if (folder.size() >= 2 && std::isalpha(static_cast<unsigned char>(folder[0])) &&
        folder[1] == ':')
        return true;
    for (const std::string& seg : split_tokens(folder))
        if (seg == "..") return true;
    // split_tokens also splits on spaces; ".." as a path segment with
    // either separator is what matters, spaces inside a name are legal,
    // so re-check with separator-only splitting:
    size_t pos = 0;
    while (pos <= folder.size()) {
        size_t sep = folder.find_first_of("/\\", pos);
        std::string seg = folder.substr(
            pos, sep == std::string::npos ? sep : sep - pos);
        if (seg == "..") return true;
        if (sep == std::string::npos) break;
        pos = sep + 1;
    }
    return false;
}
inline std::string normalize_extensions(const std::string& raw, bool& dropped) {
    dropped = false;
    std::vector<std::string> kept;
    for (std::string tok : split_tokens(raw)) {
        std::string t = lower_ascii(trim(tok));
        if (!t.empty() && t[0] == '.') t.erase(0, 1);
        bool ok = !t.empty() && !has_control(t);
        for (char c : t)
            if (c == '/' || c == '\\' || c == '*' || c == '"' || c == '\'') ok = false;
        if (!ok) {
            dropped = true;
            continue;
        }
        kept.push_back(t);
    }
    std::string out;
    for (size_t i = 0; i < kept.size(); ++i) {
        if (i) out += ' ';
        out += kept[i];
    }
    return out;
}
inline std::string category_json_text(const NormalizedCategory& c) {
    std::string out = "{\"name\":" + json_quote(c.name);
    if (!c.folder.empty()) out += ",\"folder\":" + json_quote(c.folder);
    if (!c.extensions.empty()) out += ",\"extensions\":" + json_quote(c.extensions);
    if (!c.domains.empty()) out += ",\"domains\":" + json_quote(c.domains);
    if (!c.mime.empty()) out += ",\"mime\":" + json_quote(c.mime);
    if (c.min_size) out += ",\"min_size\":" + std::to_string(*c.min_size);
    if (c.max_size) out += ",\"max_size\":" + std::to_string(*c.max_size);
    return out + "}";
}

// Validate the native categories JSON array (the shape main.cpp's router
// reads). Returns false only for an unparseable/non-array root (an error
// issue); per-entry problems are warnings and the entry is dropped or
// repaired, mirroring the router's skip behaviour and Python's
// safe_folder fallback (folder outside the base -> category name).
inline bool validate_categories_json(
        const std::string& text, std::vector<NormalizedCategory>& out,
        std::string& normalized_json, std::vector<OptionIssue>& issues) {
    out.clear();
    normalized_json.clear();
    if (trim(text).empty()) return true;  // no custom rules: native defaults
    Json root;
    auto fail = [&](const char* msg) {
        issues.push_back({"categories", OptionIssueCode::invalid_categories_json,
                          true, msg});
        out.clear();
        normalized_json.clear();
        return false;
    };
    if (!JsonParser(text).parse(root)) return fail("categories is not valid JSON");
    if (root.type != Json::Type::array)
        return fail("categories must be a JSON array of rule objects "
                    "(the Python {name:{folder,extensions}} dict shape "
                    "must be converted first)");

    std::set<std::string> seen_names;
    for (const Json& entry : root.items) {
        if (entry.type != Json::Type::object) {
            issues.push_back({"categories",
                              OptionIssueCode::category_entry_dropped, false,
                              "category entry is not an object; skipped"});
            continue;
        }
        auto str_field = [&](const char* key, std::string& dst, bool& bad_type) {
            const Json* v = entry.get(key);
            if (!v) return;
            if (v->type != Json::Type::string) {
                bad_type = true;
                return;
            }
            dst = v->text;
        };
        NormalizedCategory c;
        bool bad_type = false;
        str_field("name", c.name, bad_type);
        str_field("folder", c.folder, bad_type);
        std::string ext_raw, domains_raw, mime_raw;
        str_field("extensions", ext_raw, bad_type);
        str_field("domains", domains_raw, bad_type);
        str_field("mime", mime_raw, bad_type);
        c.name = trim(c.name);
        if (bad_type) {
            issues.push_back({"categories",
                              OptionIssueCode::category_entry_dropped, false,
                              "category has a known field with a non-string "
                              "type; field ignored"});
        }
        if (c.name.empty() || has_control(c.name)) {
            issues.push_back({"categories",
                              OptionIssueCode::category_entry_dropped, false,
                              "category without a usable name; skipped"});
            continue;
        }
        std::string name_key = lower_ascii(c.name);
        if (!seen_names.insert(name_key).second) {
            issues.push_back({"categories",
                              OptionIssueCode::category_entry_dropped, false,
                              "duplicate category name '" + c.name +
                                  "'; first entry kept"});
            continue;
        }
        bool ext_dropped = false;
        c.extensions = normalize_extensions(ext_raw, ext_dropped);
        if (ext_dropped) {
            issues.push_back({"categories",
                              OptionIssueCode::category_entry_dropped, false,
                              "category '" + c.name +
                                  "' had invalid extension tokens; dropped"});
        }
        c.domains = domains_raw;
        c.mime = mime_raw;
        auto size_field = [&](const char* key,
                              std::optional<std::int64_t>& dst) {
            const Json* v = entry.get(key);
            if (!v) return;
            if (v->type != Json::Type::number ||
                v->text.find_first_of(".eE") != std::string::npos) {
                issues.push_back({"categories",
                                  OptionIssueCode::category_entry_dropped,
                                  false,
                                  std::string("category '") + c.name +
                                      "' has a non-integer " + key +
                                      "; ignored"});
                return;
            }
            try {
                dst = std::stoll(v->text);
            } catch (...) {
                issues.push_back({"categories",
                                  OptionIssueCode::category_entry_dropped,
                                  false,
                                  std::string("category '") + c.name +
                                      "' has an unparseable " + key +
                                      "; ignored"});
            }
        };
        size_field("min_size", c.min_size);
        size_field("max_size", c.max_size);
        c.folder = trim(c.folder);
        if (folder_is_unsafe(c.folder)) {
            issues.push_back({"categories",
                              OptionIssueCode::category_folder_unsafe, false,
                              "category '" + c.name +
                                  "' folder escapes the download base; "
                                  "replaced with the category name"});
            c.folder = c.name;
        }
        bool has_criteria = !c.extensions.empty() || !trim(c.domains).empty() ||
                            !trim(c.mime).empty() ||
                            (c.min_size && *c.min_size > 0) ||
                            (c.max_size && *c.max_size > 0);
        if (!has_criteria) {
            issues.push_back({"categories",
                              OptionIssueCode::category_no_criteria, false,
                              "category '" + c.name +
                                  "' has no routing criteria; the native "
                                  "router skips it (manual selection only)"});
        }
        out.push_back(std::move(c));
    }
    normalized_json = "[";
    for (size_t i = 0; i < out.size(); ++i) {
        if (i) normalized_json += ",";
        normalized_json += category_json_text(out[i]);
    }
    normalized_json += "]";
    return true;
}

inline std::string normalize_proxy_bypass(const std::string& raw,
                                          std::vector<OptionIssue>& issues) {
    // core/network.py configure_proxy: split on ';' after mapping ',' and
    // spaces to ';', lowercase patterns, rejoin with ';'.
    if (has_control(raw)) {
        issues.push_back({"proxy_bypass",
                          OptionIssueCode::control_characters, true,
                          "proxy bypass contains control characters"});
        return "";
    }
    std::string out;
    for (std::string tok : split_tokens(raw)) {
        std::string t = lower_ascii(trim(tok));
        if (t.empty()) continue;
        if (!out.empty()) out += ';';
        out += t;
    }
    return out;
}
// Validate/normalize one proxy URL. Empty is valid (direct connection).
// Native-strict: scheme http/https (added when bare host:port), host must
// be a hostname/IPv4/localhost or bracketed IPv6, optional port 1..65535,
// no userinfo (credentials must not sit in a plain proxy setting), no
// path, whitespace, controls or backslashes. Invalid -> error + "".
inline std::string normalize_proxy_url(const std::string& raw,
                                       std::vector<OptionIssue>& issues) {
    std::string s = trim(raw);
    if (s.empty()) return "";
    auto fail = [&](OptionIssueCode code, const char* msg) {
        issues.push_back({"proxy_url", code, true, msg});
        return std::string("");
    };
    if (has_control(s) || s.find_first_of(" \t\\") != std::string::npos)
        return fail(OptionIssueCode::invalid_proxy,
                    "proxy URL contains whitespace, control or backslash "
                    "characters");
    std::string scheme = "http";
    std::string rest = s;
    size_t scheme_end = s.find("://");
    if (scheme_end != std::string::npos) {
        scheme = lower_ascii(s.substr(0, scheme_end));
        if (scheme != "http" && scheme != "https")
            return fail(OptionIssueCode::invalid_proxy,
                        "proxy scheme must be http or https");
        rest = s.substr(scheme_end + 3);
    }
    if (rest.empty() || rest.find_first_of("/?#") != std::string::npos)
        return fail(OptionIssueCode::invalid_proxy,
                    "proxy URL must be host[:port] with no path");
    if (rest.find('@') != std::string::npos)
        return fail(OptionIssueCode::invalid_proxy,
                    "proxy URL must not embed credentials (userinfo@host)");
    std::string host, port;
    bool ipv6 = false;
    if (rest.front() == '[') {
        size_t close = rest.find(']');
        if (close == std::string::npos || close == 1)
            return fail(OptionIssueCode::invalid_proxy,
                        "proxy IPv6 host is malformed");
        ipv6 = true;
        host = rest.substr(1, close - 1);
        if (host.find(':') == std::string::npos)
            return fail(OptionIssueCode::invalid_proxy,
                        "bracketed proxy host must be an IPv6 literal");
        for (char c : host)
            if (!std::isxdigit(static_cast<unsigned char>(c)) && c != ':' &&
                c != '.' && c != '%')
                return fail(OptionIssueCode::invalid_proxy,
                            "proxy IPv6 host has invalid characters");
        if (close + 1 < rest.size()) {
            if (rest[close + 1] != ':')
                return fail(OptionIssueCode::invalid_proxy,
                            "proxy URL is malformed after the host");
            port = rest.substr(close + 2);
        }
    } else {
        size_t colon = rest.find(':');
        if (colon != std::string::npos) {
            if (rest.find(':', colon + 1) != std::string::npos)
                return fail(OptionIssueCode::invalid_proxy,
                            "proxy host contains multiple colons "
                            "(bracket IPv6 literals)");
            host = rest.substr(0, colon);
            port = rest.substr(colon + 1);
        } else {
            host = rest;
        }
        if (host.empty() || host.front() == '.' || host.back() == '.' ||
            host.front() == '-' || host.back() == '-')
            return fail(OptionIssueCode::invalid_proxy,
                        "proxy host is empty or starts/ends with '.' or '-'");
        for (char c : host)
            if (!std::isalnum(static_cast<unsigned char>(c)) && c != '.' &&
                c != '-')
                return fail(OptionIssueCode::invalid_proxy,
                            "proxy host has characters outside [A-Za-z0-9.-]");
    }
    host = lower_ascii(host);
    if (!port.empty()) {
        if (port.size() > 5)
            return fail(OptionIssueCode::invalid_proxy_port,
                        "proxy port is out of range 1..65535");
        long n = 0;
        for (char c : port) {
            if (c < '0' || c > '9')
                return fail(OptionIssueCode::invalid_proxy_port,
                            "proxy port must be numeric");
            n = n * 10 + (c - '0');
        }
        if (n < 1 || n > 65535)
            return fail(OptionIssueCode::invalid_proxy_port,
                        "proxy port is out of range 1..65535");
        port = ":" + std::to_string(n);
    }
    return scheme + "://" + (ipv6 ? "[" + host + "]" : host) + port;
}

struct OptionsResult {
    NormalizedOptions normalized;
    std::vector<OptionIssue> issues;
    bool valid() const {  // true when no error-severity issue exists
        for (const OptionIssue& i : issues)
            if (i.is_error) return false;
        return true;
    }
    bool has_code(OptionIssueCode code) const {
        for (const OptionIssue& i : issues)
            if (i.code == code) return true;
        return false;
    }
};

// Validate/clamp a native settings model. Always returns normalized
// values (defaults applied, clamps applied); `valid()` reports whether
// any error-severity issue must block saving. Mirrors the cited Python
// constraints, with the native 1..8 max_concurrent bound noted above.
inline OptionsResult validate_options(const OptionsInput& in) {
    OptionsResult r;
    NormalizedOptions& n = r.normalized;
    auto warn = [&](const char* field, OptionIssueCode code,
                    const std::string& msg) {
        r.issues.push_back({field, code, false, msg});
    };
    auto error = [&](const char* field, OptionIssueCode code,
                     const std::string& msg) {
        r.issues.push_back({field, code, true, msg});
    };
    auto clamp_field = [&](const char* field, std::optional<std::int64_t> v,
                           std::int64_t fallback, std::int64_t lo,
                           std::int64_t hi) {
        if (!v) return fallback;
        std::int64_t c = std::max(lo, std::min(hi, *v));
        if (c != *v)
            warn(field, OptionIssueCode::value_clamped,
                 std::string(field) + " clamped from " + std::to_string(*v) +
                     " to " + std::to_string(c));
        return c;
    };

    // max_concurrent: native 1..8 (Python config_store allows 1..16).
    n.max_concurrent = clamp_field("max_concurrent", in.max_concurrent, 3, 1, 8);
    // threads: dialogs.py:356 and config_store.py:107 both clamp 1..32.
    n.threads = clamp_field("threads", in.threads, 8, 1, 32);

    // Global speed (bytes/s): floored at 0 (config_store.py:111,
    // dialogs.py:357); native globalSpeed rejects >1 GiB/s (main.cpp).
    if (in.global_speed_bytes) {
        std::int64_t v = *in.global_speed_bytes;
        if (v < 0) {
            warn("global_speed", OptionIssueCode::speed_negative_clamped,
                 "global speed clamped from " + std::to_string(v) + " to 0");
            v = 0;
        }
        if (v > kMaxGlobalSpeedBytes) {
            warn("global_speed", OptionIssueCode::value_clamped,
                 "global speed clamped to 1 GiB/s");
            v = kMaxGlobalSpeedBytes;
        }
        n.global_speed_bytes = v;
    }
    n.speed_limiter_on = in.speed_limiter_on;
    n.effective_global_speed_bytes =
        n.speed_limiter_on ? n.global_speed_bytes : 0;  // settings():3340

    if (in.host_threads) {
        for (const auto& entry : *in.host_threads) {
            std::string host = lower_ascii(trim(entry.first));
            if (host.empty() || host.find('=') != std::string::npos ||
                has_control(entry.first) ||
                host.find_first_of(" \t") != std::string::npos) {
                warn("host_threads",
                     OptionIssueCode::host_thread_entry_dropped,
                     "host_threads entry '" + entry.first + "' dropped");
                continue;
            }
            std::int64_t c = std::max(1LL, std::min(32LL, entry.second));
            if (c != entry.second)
                warn("host_threads", OptionIssueCode::value_clamped,
                     "host_threads['" + host + "'] clamped to " +
                         std::to_string(c));
            n.host_threads[host] = c;
        }
    }

    // Folders: Options OK refuses empty download/temp (dialogs.py:362-365)
    // after stripping (dialogs.py:377-378). Native startup instead treats
    // an empty/invalid temp as "use the destination folder", so the temp
    // requirement is caller-selected via temp_dir_required.
    n.download_dir = trim(in.download_dir);
    if (has_control(in.download_dir)) {
        error("download_dir", OptionIssueCode::control_characters,
              "download folder contains control characters");
        n.download_dir = strip_controls(n.download_dir);
    }
    if (n.download_dir.empty())
        error("download_dir", OptionIssueCode::empty_download_dir,
              "Download folder cannot be empty");
    n.temp_dir = trim(in.temp_dir);
    if (has_control(in.temp_dir)) {
        error("temp_dir", OptionIssueCode::control_characters,
              "chunk temporary folder contains control characters");
        n.temp_dir = strip_controls(n.temp_dir);
    }
    if (n.temp_dir.empty() && in.temp_dir_required)
        error("temp_dir", OptionIssueCode::empty_temp_dir,
              "Chunk temporary folder cannot be empty");

    n.proxy_url = normalize_proxy_url(in.proxy_url, r.issues);
    n.proxy_bypass = normalize_proxy_bypass(in.proxy_bypass, r.issues);

    // Manual UA: stripped on save (dialogs.py:386); CR/LF/control chars
    // would be header injection, and replayed headers clip at 2048
    // (app/capture.py safe_headers).
    std::string ua = trim(in.manual_user_agent);
    if (has_control(ua)) {
        error("manual_user_agent", OptionIssueCode::control_characters,
              "user agent contains control characters");
        ua = strip_controls(ua);
        ua = trim(ua);
    }
    if (clip_utf8(ua, kMaxUserAgentChars).size() != ua.size() ||
        ua.size() > kMaxUserAgentChars) {
        warn("manual_user_agent", OptionIssueCode::user_agent_too_long,
             "user agent clipped to 2048 characters");
        ua = clip_utf8(ua, kMaxUserAgentChars);
    }
    n.manual_user_agent = ua;

    std::string theme = lower_ascii(trim(in.theme));
    if (theme == "dark" || theme == "light") {
        n.theme = theme;
    } else {
        if (!theme.empty())
            warn("theme", OptionIssueCode::invalid_theme,
                 "theme '" + in.theme + "' is not dark/light; using dark");
        n.theme = "dark";  // config_store.py:121-122
    }
    std::string pv = lower_ascii(trim(in.progress_view));
    if (pv == "normal" || pv == "minimized" || pv == "none") {
        n.progress_view = pv;
    } else {
        if (!pv.empty())
            warn("progress_view", OptionIssueCode::invalid_progress_view,
                 "progress_view '" + in.progress_view +
                     "' is not normal/minimized/none; using normal");
        n.progress_view = "normal";  // config_store.py:119-120
    }

    validate_categories_json(in.categories_json, n.categories,
                             n.categories_json, r.issues);

    n.show_file_info = in.show_file_info;
    n.show_completion_notification = in.show_completion_notification;
    return r;
}

} // namespace ui_parity
