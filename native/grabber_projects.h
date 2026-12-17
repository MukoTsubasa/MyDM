#pragma once

// Header-only, pure (no Win32, no SQLite) model for the site-grabber
// projects feature. main.cpp owns all windows, fetching and persistence;
// this header owns the data shapes, validation, scan policy, category
// inference, selection model and the settings-blob encode/decode that
// main.cpp backs with its native_settings table (Store::setting /
// set_setting, main.cpp:403-426).
//
// Parity sources (live Python, the source of truth):
//  * app/dialogs.py GrabberDialog (1586-1800): project name / start page /
//    Scan+Stop / Page levels spinbox 0..2 / Max files / progress label /
//    Check all / Uncheck all / Save project / result columns Use,File,Type,
//    Category,Found on / _settings (1668-1674) / _load_project (1676-1681) /
//    _refresh_results (1683-1692) / _toggle_selection (1694-1704) /
//    _check_all (1706-1709) / _scan validation (1711-1730) / _pump progress
//    strings (1732-1754) / _stop_scan (1761-1764) / _save_project (1766-1777)
//    / _ok fallback-to-all (1779-1790).
//  * core/downloader.py:1677-1689 list/get/save/delete grabber projects,
//    delegating to core/state.py:237-292 (table grabber_projects at
//    state.py:92-101: name UNIQUE, settings_json, files_json, visited_json,
//    status default 'idle', created_at/updated_at REAL epoch seconds;
//    save strips the name and rejects empty, ON CONFLICT(name) keeps the
//    original created_at and bumps updated_at; get/delete use the name
//    EXACTLY as given, no strip; list ORDER BY updated_at DESC, id).
//  * core/grabber.py: PAGE_EXT/MEDIA_EXT (27-31), _extension (34-37),
//    _is_public_http (40-45), _LinkParser._add file item shape (65-80),
//    category_for (118-133), GrabberScanner.run clamps/caps (156-206):
//    depth max(0,min(2,...)), max_files max(1,min(5000,...)) with the
//    `or 200` falsy default, MAX_PROJECT_PAGES=200, 120s time limit,
//    allowed-extension filter, seen-file dedupe, same-site child enqueue,
//    "done" event carrying {files, visited}.
//
// Category note (deliberate, documented divergence): the grabber's
// per-file "category" label and the Category column come from
// core/grabber.py category_for (118-133) and are persisted in the project.
// That is NOT the same extension routing main.cpp category_folder
// (main.cpp:2081-2196) / category_parity.h python_default_rules apply to a
// finished download (e.g. grabber: wav->General, wma->Music, mpeg->Video,
// appx->Programs, zst/odt/dmg->General; router defaults differ). This
// header therefore mirrors category_for exactly for the grabber label and
// additionally maps a grabber category to the same-named native folder
// (category_folder_name_for_grabber_category); main.cpp still routes the
// actual download through its existing category_folder rules. Do not
// "unify" the two sets without changing Python.
//
// Quirk mirrored on purpose: GrabberScanner sets
//   item["category"] = category_for(item["url"], item["title"])
// (grabber.py:191), i.e. the anchor TITLE is passed as the filename whose
// extension decides the category. A titled mp3 ("My Song") therefore gets
// category "General", while an untitled one gets "Music".

#include "json.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace grabber_projects {

// ------------------------------------------------------------------ //
// Constants mirroring core/grabber.py / app/dialogs.py               //
// ------------------------------------------------------------------ //

inline constexpr std::int64_t kDefaultMaxFiles = 200;    // dialogs.py:1610,1671; grabber.py:159
inline constexpr std::int64_t kMaxProjectFiles = 5000;   // grabber.py:26 MAX_PROJECT_FILES
inline constexpr std::size_t kMaxProjectPages = 200;     // grabber.py:25 MAX_PROJECT_PAGES
inline constexpr double kScanTimeLimitSeconds = 120.0;   // grabber.py:172
inline constexpr std::size_t kMaxTitleLength = 200;      // grabber.py:77 title[:200]

// Exact UI strings copied from app/dialogs.py.
inline const char* kEnterUrlError = "Enter a http(s) page URL.";                    // dialogs.py:1714
inline const char* kNumbersError = "Page levels and maximum files must be numbers."; // dialogs.py:1719
inline const char* kEnterProjectNameError = "Enter a project name.";                // dialogs.py:1769
inline const char* kScanTimeLimitText = "Scan time limit reached.";                 // grabber.py:173

// ------------------------------------------------------------------ //
// Small text helpers (ASCII-oriented, UTF-8 bytes pass through)      //
// ------------------------------------------------------------------ //

namespace detail {

inline std::string trim(const std::string& value) {
    std::size_t first = 0;
    while (first < value.size() &&
           std::isspace(static_cast<unsigned char>(value[first])))
        ++first;
    std::size_t last = value.size();
    while (last > first &&
           std::isspace(static_cast<unsigned char>(value[last - 1])))
        --last;
    return value.substr(first, last - first);
}

inline std::string lower_ascii(std::string value) {
    for (char& ch : value)
        ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    return value;
}

inline std::string upper_ascii(std::string value) {
    for (char& ch : value)
        ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
    return value;
}

// Strict integer text: optional '-', then digits only (after trimming).
inline bool parse_integer_text(const std::string& raw, std::int64_t& out) {
    const std::string text = trim(raw);
    if (text.empty()) return false;
    std::size_t i = 0;
    if (text[i] == '-') {
        if (text.size() == 1) return false;
        ++i;
    }
    for (; i < text.size(); ++i)
        if (!std::isdigit(static_cast<unsigned char>(text[i]))) return false;
    try {
        std::size_t used = 0;
        long long parsed = std::stoll(text, &used, 10);
        if (used != text.size()) return false;
        out = static_cast<std::int64_t>(parsed);
        return true;
    } catch (...) {
        return false;
    }
}

inline bool parse_json_integer(const Json* value, std::int64_t& out) {
    if (!value) return false;
    if (value->type == Json::Type::number) {
        if (value->text.find_first_of(".eE") == std::string::npos)
            return parse_integer_text(value->text, out);
        try {
            std::size_t used = 0;
            double parsed = std::stod(value->text, &used);
            if (used != value->text.size() || std::floor(parsed) != parsed ||
                parsed < -9.0e15 || parsed > 9.0e15)
                return false;
            out = static_cast<std::int64_t>(parsed);
            return true;
        } catch (...) {
            return false;
        }
    }
    if (value->type == Json::Type::string)
        return parse_integer_text(value->text, out);
    return false;
}

inline bool parse_json_epoch(const Json* value, double& out) {
    if (!value) return false;
    if (value->type == Json::Type::number ||
        value->type == Json::Type::string) {
        try {
            std::size_t used = 0;
            double parsed = std::stod(value->text, &used);
            if (used != value->text.size()) return false;
            out = parsed;
            return true;
        } catch (...) {
            return false;
        }
    }
    return false;
}

inline std::string epoch_to_json(double value) {
    if (std::isfinite(value) && std::floor(value) == value &&
        std::fabs(value) < 9.0e15)
        return std::to_string(static_cast<std::int64_t>(value));
    char buffer[64];
    std::snprintf(buffer, sizeof(buffer), "%.17g", value);
    return buffer;
}

inline bool ext_in(const std::string& ext, const char* const* list,
                   std::size_t count) {
    for (std::size_t i = 0; i < count; ++i)
        if (ext == list[i]) return true;
    return false;
}

} // namespace detail

// ------------------------------------------------------------------ //
// URL helpers mirroring core/grabber.py                              //
// ------------------------------------------------------------------ //

// core/grabber.py:34-37 _extension: basename of the URL path, text after
// the last '.', lower-cased; "" when there is no dot. Query/fragment are
// not part of the path (urlsplit), so they are stripped first.
inline std::string url_extension(const std::string& url) {
    std::size_t end = url.find_first_of("?#");
    std::string path = end == std::string::npos ? url : url.substr(0, end);
    std::size_t slash = path.find_last_of('/');
    std::string name = slash == std::string::npos ? path : path.substr(slash + 1);
    std::size_t dot = name.find_last_of('.');
    if (dot == std::string::npos) return "";
    return detail::lower_ascii(name.substr(dot + 1));
}

// Path basename with query/fragment stripped. This is the pre-sanitized
// candidate filename; main.cpp must still pass it through its existing
// filename_from_url/safe_download_name (main.cpp:1277-1286).
inline std::string url_basename(const std::string& url) {
    std::size_t end = url.find_first_of("?#");
    std::string path = end == std::string::npos ? url : url.substr(0, end);
    std::size_t slash = path.find_last_of('/');
    return slash == std::string::npos ? path : path.substr(slash + 1);
}

// core/grabber.py:31 PAGE_EXT.
inline bool is_page_extension(const std::string& ext) {
    static const char* const page_ext[] = {"", "html", "htm", "shtml",
                                           "php", "asp", "aspx", "jsp"};
    return detail::ext_in(detail::lower_ascii(ext), page_ext, 8);
}

inline bool is_page_url(const std::string& url) {
    return is_page_extension(url_extension(url));
}

// Lower-cased netloc (authority without scheme), as urlsplit().netloc:
// "" for relative URLs and for schemes without an authority.
inline std::string url_netloc(const std::string& url) {
    std::string rest;
    if (url.rfind("//", 0) == 0) {
        rest = url.substr(2);
    } else {
        std::size_t scheme = url.find("://");
        if (scheme == std::string::npos) return "";
        rest = url.substr(scheme + 3);
    }
    std::size_t end = rest.find_first_of("/?#");
    if (end != std::string::npos) rest.resize(end);
    return detail::lower_ascii(rest);
}

// Lower-cased hostname: netloc minus userinfo and port, brackets removed.
inline std::string url_hostname(const std::string& url) {
    std::string host = url_netloc(url);
    std::size_t at = host.rfind('@');
    if (at != std::string::npos) host.erase(0, at + 1);
    if (!host.empty() && host.front() == '[') {
        std::size_t close = host.find(']');
        return close == std::string::npos ? host.substr(1)
                                         : host.substr(1, close - 1);
    }
    std::size_t colon = host.find(':');
    if (colon != std::string::npos) host.resize(colon);
    return host;
}

// core/grabber.py:40-45 _is_public_http.
inline bool is_public_http_url(const std::string& url) {
    std::size_t scheme_end = url.find("://");
    if (scheme_end == std::string::npos) return false;
    std::string scheme = detail::lower_ascii(url.substr(0, scheme_end));
    if (scheme != "http" && scheme != "https") return false;
    std::string host = url_hostname(url);
    return !host.empty() && host != "localhost" && host != "127.0.0.1" &&
           host != "::1";
}

// app/dialogs.py:1713 _scan gate: stripped text must start with the
// literal (case-sensitive) "http://" or "https://".
inline bool has_http_prefix(const std::string& url) {
    const std::string trimmed = detail::trim(url);
    return trimmed.rfind("http://", 0) == 0 || trimmed.rfind("https://", 0) == 0;
}

// core/grabber.py:160-161,201-203: child pages are followed only on the
// same site (netloc equality; an empty start netloc matches everything).
inline bool same_site_as(const std::string& page_url, const std::string& start_url) {
    std::string site = url_netloc(start_url);
    return site.empty() || url_netloc(page_url) == site;
}

// ------------------------------------------------------------------ //
// Category inference: core/grabber.py:118-133 category_for           //
// ------------------------------------------------------------------ //

inline std::string category_for(const std::string& url,
                                const std::string& filename = "") {
    // _extension(filename or url): a non-empty filename/title wins.
    const std::string ext = url_extension(filename.empty() ? url : filename);
    static const char* const music[] = {"mp3", "m4a", "aac", "flac",
                                        "ogg", "opus", "wma"};
    if (detail::ext_in(ext, music, 7)) return "Music";
    // MEDIA_EXT (grabber.py:27-30) minus the music extensions above, plus
    // {"mpeg","mpg","m4v","webm","mkv"} (webm/mkv already in MEDIA_EXT).
    static const char* const video[] = {"mp4", "webm", "mkv", "m3u8", "mpd",
                                        "avi", "mov", "wmv", "flv", "ts",
                                        "mpeg", "mpg", "m4v"};
    if (detail::ext_in(ext, video, 13)) return "Video";
    static const char* const compressed[] = {"zip", "rar", "7z", "gz",
                                             "bz2", "xz", "tar", "iso"};
    if (detail::ext_in(ext, compressed, 8)) return "Compressed";
    static const char* const programs[] = {"exe", "msi", "appx", "msix",
                                           "apk", "deb", "rpm"};
    if (detail::ext_in(ext, programs, 7)) return "Programs";
    static const char* const documents[] = {"pdf", "doc", "docx", "xls",
                                            "xlsx", "ppt", "pptx", "txt",
                                            "rtf", "epub", "csv"};
    if (detail::ext_in(ext, documents, 11)) return "Documents";
    static const char* const images[] = {"jpg", "jpeg", "png", "gif",
                                         "webp", "bmp", "tiff", "svg"};
    if (detail::ext_in(ext, images, 8)) return "Images";
    return "General";
}

// Same-named native subfolder for a grabber category ("General" -> "",
// i.e. the download root; cf. category_folder returning "" in main.cpp).
inline std::string category_folder_name_for_grabber_category(
    const std::string& category) {
    if (category == "Music" || category == "Video" ||
        category == "Compressed" || category == "Programs" ||
        category == "Documents" || category == "Images")
        return category;
    return "";
}

// ------------------------------------------------------------------ //
// Settings + scan policy                                             //
// ------------------------------------------------------------------ //

struct GrabberSettings {
    std::string url;
    std::int64_t max_files = kDefaultMaxFiles;
    std::int64_t depth = 0;
    std::string allowed_extensions;

    bool operator==(const GrabberSettings& other) const {
        return url == other.url && max_files == other.max_files &&
               depth == other.depth &&
               allowed_extensions == other.allowed_extensions;
    }
    bool operator!=(const GrabberSettings& other) const {
        return !(*this == other);
    }
};

// core/grabber.py:158 depth = max(0, min(2, int(... or 0))).
inline int clamp_depth(std::int64_t depth) {
    if (depth < 0) return 0;
    if (depth > 2) return 2;
    return static_cast<int>(depth);
}

// core/grabber.py:159 int(settings.get("max_files", 200) or 200) clamped
// to [1, MAX_PROJECT_FILES]: 0 (and a missing/empty field, which callers
// pass as 0) means the 200 default; negatives clamp to 1.
inline std::int64_t normalize_max_files(std::int64_t max_files) {
    if (max_files == 0) return kDefaultMaxFiles;
    if (max_files < 0) return 1;
    if (max_files > kMaxProjectFiles) return kMaxProjectFiles;
    return max_files;
}

// core/grabber.py:160-161: lower-cased, leading dots stripped, commas
// treated as separators.
inline std::set<std::string> parse_allowed_extensions(
    const std::string& text) {
    std::set<std::string> allowed;
    std::string cleaned = text;
    for (char& ch : cleaned)
        if (ch == ',') ch = ' ';
    std::size_t pos = 0;
    while (pos < cleaned.size()) {
        while (pos < cleaned.size() &&
               std::isspace(static_cast<unsigned char>(cleaned[pos])))
            ++pos;
        std::size_t end = pos;
        while (end < cleaned.size() &&
               !std::isspace(static_cast<unsigned char>(cleaned[end])))
            ++end;
        if (end > pos) {
            std::string token = detail::lower_ascii(cleaned.substr(pos, end - pos));
            std::size_t dots = 0;
            while (dots < token.size() && token[dots] == '.') ++dots;
            token.erase(0, dots); // str.lstrip(".")
            if (!token.empty()) allowed.insert(token);
        }
        pos = end;
    }
    return allowed;
}

// core/grabber.py:186: an empty extension is never filtered out.
inline bool extension_filtered(const std::string& ext,
                               const std::set<std::string>& allowed) {
    return !allowed.empty() && !ext.empty() &&
           allowed.count(detail::lower_ascii(ext)) == 0;
}

// app/dialogs.py:1668-1674 _settings() + _scan numeric validation
// (1716-1721). Empty depth text -> 0, empty max-files text -> 200
// (Python `int(self.limit.get() or 200)`); the parsed integers are stored
// RAW (the scanner clamps them later). On failure returns false and sets
// error to kNumbersError.
inline bool parse_settings_ui(const std::string& url_text,
                              const std::string& depth_text,
                              const std::string& max_files_text,
                              const std::string& allowed_extensions,
                              GrabberSettings& out, std::string& error) {
    GrabberSettings parsed;
    parsed.url = detail::trim(url_text);
    parsed.allowed_extensions = allowed_extensions;
    const std::string depth = detail::trim(depth_text);
    const std::string limit = detail::trim(max_files_text);
    if (depth.empty()) {
        parsed.depth = 0;
    } else if (!detail::parse_integer_text(depth, parsed.depth)) {
        error = kNumbersError;
        return false;
    }
    if (limit.empty()) {
        parsed.max_files = kDefaultMaxFiles;
    } else if (!detail::parse_integer_text(limit, parsed.max_files)) {
        error = kNumbersError;
        return false;
    }
    out = parsed;
    error.clear();
    return true;
}

// Effective scan plan = settings normalized the way GrabberScanner.run
// normalizes them (grabber.py:157-161).
struct ScanPlan {
    std::string url;
    int depth = 0;
    std::int64_t max_files = kDefaultMaxFiles;
    std::set<std::string> allowed_extensions;
};

inline ScanPlan make_scan_plan(const GrabberSettings& settings) {
    ScanPlan plan;
    plan.url = detail::trim(settings.url);
    plan.depth = clamp_depth(settings.depth);
    plan.max_files = normalize_max_files(settings.max_files);
    plan.allowed_extensions =
        parse_allowed_extensions(settings.allowed_extensions);
    return plan;
}

// core/grabber.py:198 `if level < depth`.
inline bool can_follow_links(std::int64_t level, int depth) {
    return level < depth;
}

// core/grabber.py:172: strictly greater than 120s aborts the scan.
inline bool scan_time_limit_reached(double elapsed_seconds) {
    return elapsed_seconds > static_cast<double>(kScanTimeLimitSeconds);
}

// ------------------------------------------------------------------ //
// File item (core/grabber.py:76-80 + scanner-added "category")       //
// ------------------------------------------------------------------ //

struct GrabberFile {
    std::string url;
    std::string title;
    std::string ext;
    std::string source_page;
    std::string category = "General"; // dialogs.py:1690 display default
    bool selected = false;
    std::string status = "discovered";

    bool operator==(const GrabberFile& other) const {
        return url == other.url && title == other.title && ext == other.ext &&
               source_page == other.source_page &&
               category == other.category && selected == other.selected &&
               status == other.status;
    }
    bool operator!=(const GrabberFile& other) const { return !(*this == other); }
};

// core/grabber.py:76-80 _LinkParser._add item dict (title truncated to
// 200 chars). The scanner fills in "category" when accepting the file.
inline GrabberFile make_discovered_file(const std::string& url,
                                        const std::string& title,
                                        const std::string& source_page) {
    GrabberFile item;
    item.url = url;
    item.title = title.substr(0, kMaxTitleLength);
    item.ext = url_extension(url);
    item.source_page = source_page;
    item.category = ""; // set by the scanner (grabber.py:191)
    item.selected = false;
    item.status = "discovered";
    return item;
}

// app/dialogs.py:1686-1692 _refresh_results row values.
struct GrabberFileRow {
    std::string use_glyph; // "✓" (U+2713) when selected, else ""
    std::string name;      // title or url basename
    std::string type;      // (ext or "file") upper-cased
    std::string category;
    std::string source; // Found on
};

inline GrabberFileRow display_row(const GrabberFile& item) {
    GrabberFileRow row;
    row.use_glyph = item.selected ? "\xE2\x9C\x93" : "";
    // dialogs.py:1688 item["url"].rsplit("/", 1)[-1] verbatim: the query
    // string is KEPT in the displayed name (unlike a download filename).
    std::size_t slash = item.url.find_last_of('/');
    std::string raw_name = slash == std::string::npos ? item.url
                                                      : item.url.substr(slash + 1);
    row.name = !item.title.empty() ? item.title : raw_name;
    row.type = detail::upper_ascii(item.ext.empty() ? "file" : item.ext);
    row.category = item.category;
    row.source = item.source_page;
    return row;
}

// ------------------------------------------------------------------ //
// Progress text: exact strings from app/dialogs.py / grabber.py      //
// ------------------------------------------------------------------ //

inline std::string progress_no_scan() { return "No scan yet."; } // dialogs.py:1634
inline std::string progress_scanning_start() {
    return "Scanning\xE2\x80\xA6"; // "Scanning…" dialogs.py:1724
}
inline std::string progress_found_files(std::size_t found_count) {
    // dialogs.py:1740  f"Found {len(self.found)} file(s)…"
    return "Found " + std::to_string(found_count) + " file(s)\xE2\x80\xA6";
}
inline std::string progress_scanning_page(const std::string& url) {
    return "Scanning " + url; // dialogs.py:1742
}
inline std::string progress_done(std::size_t found_count,
                                 std::size_t visited_count) {
    // dialogs.py:1747-1748
    return "Found " + std::to_string(found_count) + " file(s) on " +
           std::to_string(visited_count) + " page(s).";
}
inline std::string progress_stopping() {
    return "Stopping\xE2\x80\xA6"; // "Stopping…" dialogs.py:1764
}
inline std::string progress_loaded(const std::string& name,
                                   std::size_t file_count) {
    // dialogs.py:1680-1681  (curly quotes U+201C/U+201D)
    return "Loaded " + std::to_string(file_count) +
           " file(s) from project \xE2\x80\x9C" + name + "\xE2\x80\x9D.";
}
inline std::string progress_project_saved(const std::string& name) {
    // dialogs.py:1772  f"Project “{name}” saved."
    return "Project \xE2\x80\x9C" + name + "\xE2\x80\x9D saved.";
}

// ------------------------------------------------------------------ //
// Project model + JSON (core/state.py:92-101,254-283 row shape)      //
// ------------------------------------------------------------------ //

struct GrabberProject {
    std::string name;
    GrabberSettings settings;
    std::vector<GrabberFile> files;
    std::vector<std::string> visited;
    std::string status = "idle";
    double created_at = 0.0; // epoch seconds (REAL in Python)
    double updated_at = 0.0;

    bool operator==(const GrabberProject& other) const {
        return name == other.name && settings == other.settings &&
               files == other.files && visited == other.visited &&
               status == other.status && created_at == other.created_at &&
               updated_at == other.updated_at;
    }
    bool operator!=(const GrabberProject& other) const {
        return !(*this == other);
    }
};

// Serialize one project to the Python row-dict JSON shape:
// {"name","settings":{url,max_files,depth,allowed_extensions},
//  "files":[{url,title,ext,source_page,category,selected,status}],
//  "visited":[...],"status","created_at","updated_at"}.
inline std::string serialize_project_json(const GrabberProject& project) {
    std::string out = "{\"name\":";
    out += json_quote(project.name);
    out += ",\"settings\":{\"url\":";
    out += json_quote(project.settings.url);
    out += ",\"max_files\":" + std::to_string(project.settings.max_files);
    out += ",\"depth\":" + std::to_string(project.settings.depth);
    out += ",\"allowed_extensions\":";
    out += json_quote(project.settings.allowed_extensions);
    out += "},\"files\":[";
    for (std::size_t i = 0; i < project.files.size(); ++i) {
        const GrabberFile& item = project.files[i];
        if (i) out += ',';
        out += "{\"url\":";
        out += json_quote(item.url);
        out += ",\"title\":";
        out += json_quote(item.title);
        out += ",\"ext\":";
        out += json_quote(item.ext);
        out += ",\"source_page\":";
        out += json_quote(item.source_page);
        out += ",\"category\":";
        out += json_quote(item.category);
        out += ",\"selected\":";
        out += item.selected ? "true" : "false";
        out += ",\"status\":";
        out += json_quote(item.status);
        out += '}';
    }
    out += "],\"visited\":[";
    for (std::size_t i = 0; i < project.visited.size(); ++i) {
        if (i) out += ',';
        out += json_quote(project.visited[i]);
    }
    out += "],\"status\":";
    out += json_quote(project.status.empty() ? "idle" : project.status);
    out += ",\"created_at\":" + detail::epoch_to_json(project.created_at);
    out += ",\"updated_at\":" + detail::epoch_to_json(project.updated_at);
    out += '}';
    return out;
}

namespace detail {

inline bool string_field(const Json& object, const char* key,
                         const std::string& context, std::string& out,
                         bool required, std::string& error) {
    const Json* value = object.get(key);
    if (!value) {
        if (required) {
            error = context + ": missing required string field '" + key + "'";
            return false;
        }
        return true; // leave default
    }
    if (value->type != Json::Type::string) {
        error = context + ": field '" + key + "' must be a string";
        return false;
    }
    out = value->text;
    return true;
}

inline bool parse_project_value(const Json& root, GrabberProject& out,
                                std::string& error) {
    if (root.type != Json::Type::object) {
        error = "grabber project must be a JSON object";
        return false;
    }
    GrabberProject project;
    if (!string_field(root, "name", "project", project.name, true, error))
        return false;

    if (const Json* settings = root.get("settings")) {
        if (settings->type != Json::Type::object) {
            error = "project.settings must be an object";
            return false;
        }
        if (!string_field(*settings, "url", "project.settings",
                          project.settings.url, false, error))
            return false;
        if (!string_field(*settings, "allowed_extensions", "project.settings",
                          project.settings.allowed_extensions, false, error))
            return false;
        if (const Json* value = settings->get("max_files")) {
            if (!parse_json_integer(value, project.settings.max_files)) {
                error = "project.settings.max_files must be an integer";
                return false;
            }
        }
        if (const Json* value = settings->get("depth")) {
            if (!parse_json_integer(value, project.settings.depth)) {
                error = "project.settings.depth must be an integer";
                return false;
            }
        }
    }

    if (const Json* files = root.get("files")) {
        if (files->type != Json::Type::array) {
            error = "project.files must be an array";
            return false;
        }
        for (std::size_t i = 0; i < files->items.size(); ++i) {
            const Json& entry = files->items[i];
            const std::string context =
                "project.files[" + std::to_string(i) + "]";
            if (entry.type != Json::Type::object) {
                error = context + " must be an object";
                return false;
            }
            GrabberFile item;
            if (!string_field(entry, "url", context, item.url, true, error))
                return false;
            bool has_ext = entry.get("ext") != nullptr;
            if (!string_field(entry, "title", context, item.title, false, error) ||
                !string_field(entry, "ext", context, item.ext, false, error) ||
                !string_field(entry, "source_page", context, item.source_page,
                              false, error) ||
                !string_field(entry, "category", context, item.category,
                              false, error) ||
                !string_field(entry, "status", context, item.status, false,
                              error))
                return false;
            if (!has_ext) item.ext = url_extension(item.url);
            if (const Json* selected = entry.get("selected")) {
                if (selected->type != Json::Type::boolean) {
                    error = context + ".selected must be a boolean";
                    return false;
                }
                item.selected = selected->text == "true";
            }
            project.files.push_back(item);
        }
    }

    if (const Json* visited = root.get("visited")) {
        if (visited->type != Json::Type::array) {
            error = "project.visited must be an array";
            return false;
        }
        for (const Json& entry : visited->items) {
            if (entry.type != Json::Type::string) {
                error = "project.visited entries must be strings";
                return false;
            }
            project.visited.push_back(entry.text);
        }
    }

    if (!string_field(root, "status", "project", project.status, false, error))
        return false;
    if (project.status.empty()) project.status = "idle";
    if (const Json* value = root.get("created_at")) {
        if (!parse_json_epoch(value, project.created_at)) {
            error = "project.created_at must be a number";
            return false;
        }
    }
    if (const Json* value = root.get("updated_at")) {
        if (!parse_json_epoch(value, project.updated_at)) {
            error = "project.updated_at must be a number";
            return false;
        }
    }
    out = project;
    error.clear();
    return true;
}

} // namespace detail

// Parse one project object. Malformed JSON, a non-object root, wrong
// field types, a missing/non-string file "url", a non-boolean "selected"
// or a non-string "visited" entry are rejected (the Python store's
// per-column tolerant fallback, state.py:258-261, applies only to legacy
// rows already inside SQLite, not to this blob interface).
inline bool parse_project_json(const std::string& text, GrabberProject& out,
                               std::string& error) {
    Json root;
    if (!JsonParser(text).parse(root)) {
        error = "grabber project is not valid JSON";
        return false;
    }
    return detail::parse_project_value(root, out, error);
}

// ------------------------------------------------------------------ //
// Project store: pure functions over an in-memory list               //
// (mirror core/state.py:237-292; main.cpp persists the list through  //
//  the blob encode/decode below into native_settings)                //
// ------------------------------------------------------------------ //

using ProjectList = std::vector<GrabberProject>;

inline GrabberSettings& settings_of(GrabberProject& project) {
    return project.settings;
}

// Exact-name lookup (core/state.py:245-251 get uses str(name) verbatim).
inline const GrabberProject* find_project(const ProjectList& projects,
                                          const std::string& name) {
    for (const GrabberProject& project : projects)
        if (project.name == name) return &project;
    return nullptr;
}

inline GrabberProject* find_project(ProjectList& projects,
                                    const std::string& name) {
    for (GrabberProject& project : projects)
        if (project.name == name) return &project;
    return nullptr;
}

// core/state.py:264-283 save: name is stripped, empty -> None (the dialog
// shows kEnterProjectNameError), status defaults to "idle", an existing
// project keeps its created_at and gets a fresh updated_at (`now` epoch
// seconds; pass the caller's clock). Mirrors ON CONFLICT(name) DO UPDATE.
inline bool save_project(ProjectList& projects, GrabberProject project,
                         double now, std::string& error) {
    project.name = detail::trim(project.name);
    if (project.name.empty()) {
        error = kEnterProjectNameError;
        return false;
    }
    if (project.status.empty()) project.status = "idle";
    if (GrabberProject* existing = find_project(projects, project.name)) {
        const double created = existing->created_at;
        *existing = project;
        existing->created_at = created != 0.0 ? created : project.created_at;
        existing->updated_at = now != 0.0 ? now : project.updated_at;
        if (existing->created_at == 0.0) existing->created_at = existing->updated_at;
    } else {
        if (project.created_at == 0.0) project.created_at = now;
        if (project.updated_at == 0.0) project.updated_at = project.created_at;
        else if (now != 0.0) project.updated_at = now;
        projects.push_back(project);
    }
    error.clear();
    return true;
}

// core/state.py:285-292 delete: exact name, returns whether a row went.
inline bool delete_project(ProjectList& projects, const std::string& name) {
    for (auto it = projects.begin(); it != projects.end(); ++it) {
        if (it->name == name) {
            projects.erase(it);
            return true;
        }
    }
    return false;
}

struct ProjectSummary {
    std::string name;
    std::size_t file_count = 0;
    double created_at = 0.0;
    double updated_at = 0.0;
    std::string status;
};

// core/state.py:237-243 list order: updated_at DESC (stable for ties,
// standing in for the row-id tiebreak). Summaries carry name, file count
// and created time for a sidebar node label.
inline std::vector<ProjectSummary> list_project_summaries(
    const ProjectList& projects) {
    std::vector<ProjectSummary> order;
    order.reserve(projects.size());
    for (const GrabberProject& project : projects) {
        ProjectSummary summary;
        summary.name = project.name;
        summary.file_count = project.files.size();
        summary.created_at = project.created_at;
        summary.updated_at = project.updated_at;
        summary.status = project.status;
        order.push_back(summary);
    }
    std::stable_sort(order.begin(), order.end(),
                     [](const ProjectSummary& a, const ProjectSummary& b) {
                         return a.updated_at > b.updated_at;
                     });
    return order;
}

// ------------------------------------------------------------------ //
// Settings-blob encode/decode (native_settings value for main.cpp)   //
// ------------------------------------------------------------------ //

inline std::string encode_projects_blob(const ProjectList& projects) {
    std::string out = "[";
    for (std::size_t i = 0; i < projects.size(); ++i) {
        if (i) out += ',';
        out += serialize_project_json(projects[i]);
    }
    return out + "]";
}

// Empty blob text decodes to an empty store (no rows saved yet).
// Duplicate project names are rejected (the Python table is UNIQUE(name)).
inline bool decode_projects_blob(const std::string& text, ProjectList& out,
                                 std::string& error) {
    if (detail::trim(text).empty()) {
        out.clear();
        error.clear();
        return true;
    }
    Json root;
    if (!JsonParser(text).parse(root)) {
        error = "grabber projects blob is not valid JSON";
        return false;
    }
    if (root.type != Json::Type::array) {
        error = "grabber projects blob must be a JSON array";
        return false;
    }
    ProjectList parsed;
    for (std::size_t i = 0; i < root.items.size(); ++i) {
        GrabberProject project;
        if (!detail::parse_project_value(root.items[i], project, error)) {
            error = "blob[" + std::to_string(i) + "]: " + error;
            return false;
        }
        if (find_project(parsed, project.name) != nullptr) {
            error = "duplicate grabber project name in blob: " + project.name;
            return false;
        }
        parsed.push_back(project);
    }
    out = parsed;
    error.clear();
    return true;
}

// Caller-supplied persistence callbacks (the interface main.cpp backs
// with Store::setting/set_setting on key "grabber_projects_v1").
struct ProjectStoreCallbacks {
    // Returns the stored blob text ("" when nothing is stored).
    std::function<std::string()> load_blob;
    // Persists the blob text; returns false on failure.
    std::function<bool(const std::string&)> save_blob;
};

inline bool load_projects(const ProjectStoreCallbacks& callbacks,
                          ProjectList& out, std::string& error) {
    if (!callbacks.load_blob) {
        error = "grabber project load callback is not set";
        return false;
    }
    return decode_projects_blob(callbacks.load_blob(), out, error);
}

inline bool persist_projects(const ProjectList& projects,
                             const ProjectStoreCallbacks& callbacks,
                             std::string& error) {
    if (!callbacks.save_blob) {
        error = "grabber project save callback is not set";
        return false;
    }
    if (!callbacks.save_blob(encode_projects_blob(projects))) {
        error = "grabber projects blob could not be stored";
        return false;
    }
    error.clear();
    return true;
}

// ------------------------------------------------------------------ //
// Stop/cancel token (core/grabber.py:149,153-154 threading.Event)    //
// ------------------------------------------------------------------ //

struct ScanToken {
    bool cancelled = false;
    void cancel() { cancelled = true; }
    bool is_cancelled() const { return cancelled; }
    bool should_stop() const { return cancelled; }
};

// ------------------------------------------------------------------ //
// Scan accumulator: duplicate suppression + caps while scanning      //
// (core/grabber.py:163-206 GrabberScanner.run loop policy)           //
// ------------------------------------------------------------------ //

enum class PageBegin { proceed, duplicate_or_limit, time_limit_reached, cancelled };
enum class FileAccept { added, duplicate, filtered, limit_reached, cancelled };

class ScanAccumulator {
public:
    explicit ScanAccumulator(const ScanPlan& plan) : plan_(plan) {}

    const ScanPlan& plan() const { return plan_; }
    const ScanToken& token() const { return token_; }
    void cancel() { token_.cancel(); }
    bool is_cancelled() const { return token_.is_cancelled(); }

    const std::vector<GrabberFile>& files() const { return files_; }
    const std::vector<std::string>& visited() const { return visited_; }
    bool limit_reached() const {
        return static_cast<std::int64_t>(files_.size()) >= plan_.max_files;
    }
    bool should_stop() const { return token_.should_stop() || limit_reached(); }

    // grabber.py:168-177 loop head, in Python's order: skip duplicates /
    // page cap first, then the 120s check (which emits the error event),
    // then record the page as seen + visited. `elapsed_seconds` is the
    // caller's monotonic elapsed time.
    PageBegin begin_page(const std::string& url, double elapsed_seconds) {
        if (token_.is_cancelled()) return PageBegin::cancelled;
        if (seen_pages_.count(url) != 0 ||
            seen_pages_.size() >= kMaxProjectPages)
            return PageBegin::duplicate_or_limit;
        if (scan_time_limit_reached(elapsed_seconds))
            return PageBegin::time_limit_reached;
        seen_pages_.insert(url);
        visited_.push_back(url);
        return PageBegin::proceed;
    }

    // grabber.py:184-195 per-file handling, in Python's order: allowed-
    // extension filter (before dedupe), seen-file suppression, category
    // assignment (category_for(url, title) quirk), then append; the caller
    // stops the scan when limit_reached() (the `break`s at 194-197).
    FileAccept accept_file(GrabberFile item) {
        if (token_.is_cancelled()) return FileAccept::cancelled;
        if (limit_reached()) return FileAccept::limit_reached;
        item.title = item.title.substr(0, kMaxTitleLength);
        if (item.ext.empty()) item.ext = url_extension(item.url);
        if (extension_filtered(item.ext, plan_.allowed_extensions))
            return FileAccept::filtered;
        if (seen_files_.count(item.url) != 0) return FileAccept::duplicate;
        seen_files_.insert(item.url);
        item.category = category_for(item.url, item.title);
        files_.push_back(item);
        return FileAccept::added;
    }

    FileAccept accept_discovered(const std::string& url,
                                 const std::string& title,
                                 const std::string& source_page) {
        return accept_file(make_discovered_file(url, title, source_page));
    }

    // grabber.py:198-203: enqueue a child page only below the depth limit,
    // on the same site, and not already visited.
    bool should_enqueue_child(const std::string& page_url,
                              std::int64_t level) const {
        return can_follow_links(level, plan_.depth) &&
               same_site_as(page_url, plan_.url) &&
               seen_pages_.count(page_url) == 0;
    }

private:
    ScanPlan plan_;
    ScanToken token_;
    std::vector<GrabberFile> files_;
    std::vector<std::string> visited_;
    std::set<std::string> seen_files_;
    std::set<std::string> seen_pages_;
};

// ------------------------------------------------------------------ //
// Selection model (app/dialogs.py:1694-1709,1779-1782)               //
// ------------------------------------------------------------------ //

inline void check_all(std::vector<GrabberFile>& found, bool selected) {
    for (GrabberFile& item : found) item.selected = selected;
}

inline bool set_selected(std::vector<GrabberFile>& found, std::size_t index,
                         bool selected) {
    if (index >= found.size()) return false;
    found[index].selected = selected;
    return true;
}

// dialogs.py:1701 _toggle_selection ("Use" column click).
inline bool toggle_selected(std::vector<GrabberFile>& found, std::size_t index) {
    if (index >= found.size()) return false;
    found[index].selected = !found[index].selected;
    return true;
}

inline std::size_t count_selected(const std::vector<GrabberFile>& found) {
    std::size_t count = 0;
    for (const GrabberFile& item : found)
        if (item.selected) ++count;
    return count;
}

// Checked files only, in scan (list) order.
inline std::vector<GrabberFile> selected_files(
    const std::vector<GrabberFile>& found) {
    std::vector<GrabberFile> result;
    for (const GrabberFile& item : found)
        if (item.selected) result.push_back(item);
    return result;
}

// dialogs.py:1780 _ok: [selected] or ALL found when nothing is checked.
inline std::vector<GrabberFile> files_for_add(
    const std::vector<GrabberFile>& found) {
    std::vector<GrabberFile> result = selected_files(found);
    if (result.empty()) result = found;
    return result;
}

// Inputs main.cpp needs to add one selected file as a download row
// (it passes `filename` through its filename_from_url/url sanitizing and
// `category` to its label/column; actual folder routing stays with
// category_folder in main.cpp).
struct DownloadCandidate {
    std::string url;
    std::string filename; // url_basename(url), query/fragment stripped
    std::string title;
    std::string ext;
    std::string category;
    std::string source_page;
    bool selected = false;
};

inline DownloadCandidate download_candidate(const GrabberFile& item) {
    DownloadCandidate candidate;
    candidate.url = item.url;
    candidate.filename = url_basename(item.url);
    candidate.title = item.title;
    candidate.ext = item.ext;
    candidate.category = item.category;
    candidate.source_page = item.source_page;
    candidate.selected = item.selected;
    return candidate;
}

inline std::vector<DownloadCandidate> download_candidates(
    const std::vector<GrabberFile>& items) {
    std::vector<DownloadCandidate> result;
    result.reserve(items.size());
    for (const GrabberFile& item : items)
        result.push_back(download_candidate(item));
    return result;
}

// Candidates for the _ok fallback semantics (checked, else all).
inline std::vector<DownloadCandidate> candidates_for_add(
    const std::vector<GrabberFile>& found) {
    return download_candidates(files_for_add(found));
}

} // namespace grabber_projects
