// Interactive Refresh Address matching (S4).
//
// Pure, platform-free decisions shared by the UI thread and the Add URL /
// capture row paths.  They mirror the Python app's RefreshWait class
// (old-python-build/app/refresh_wait.py): a refresh wait belongs to exactly
// one job and one source page, only rows whose tab/source/Referer page equals
// that page may attach, and only a capture with the same (case-folded)
// filename and a KNOWN size equal to the old size is an exact replacement.
// Everything else is offered to the user.
//
// The wait itself is UI-only and in memory: the capture host inserts rows
// normally and the UI discovers them.  The key names below exist only so a
// startup can clear values persisted by older builds (the removed mailbox
// draft may have stored capture headers there); nothing writes them.
//
// This header performs no I/O, allocates nothing beyond std::string and is
// intentionally usable from a tiny host harness for executable tests.
#pragma once

#include <cstdint>
#include <string>
#include <string_view>

namespace refresh_wait {

// Legacy wait keys, cleared at startup.  A wait cannot survive a restart.
inline constexpr const char* kActiveKey = "refresh_wait_active";
inline constexpr const char* kTaskKey = "refresh_wait_task";
inline constexpr const char* kPageKey = "refresh_wait_page";
inline constexpr const char* kFilenameKey = "refresh_wait_filename";
inline constexpr const char* kSizeKey = "refresh_wait_size";
inline constexpr const char* kMaxIdKey = "refresh_wait_max_id";

// Keys from the removed settings-mailbox draft: they may contain a parked
// capture's headers/cookies, so startup clears them and never rewrites them.
inline constexpr const char* kLegacyOfferKeys[] = {
    "refresh_offer_url",      "refresh_offer_filename",
    "refresh_offer_size",     "refresh_offer_page",
    "refresh_offer_referer",  "refresh_offer_cookies",
    "refresh_offer_headers",  "refresh_offer_capture_id",
    "refresh_offer_source_url"};

// A browser wait is user driven; it is abandoned (with an explicit "nothing
// found" report) rather than silently scanning HTML forever.
inline constexpr unsigned long long kTimeoutMs = 10ull * 60ull * 1000ull;

// Python str.casefold for the ASCII range.  Non-ASCII bytes compare exactly;
// the capture pipeline hands both sides the same UTF-8 encoding, and ASCII
// covers the extensions/browser names this match is used for.
inline std::string fold_name(std::string_view text) {
    std::string out(text);
    for (char& ch : out)
        if (ch >= 'A' && ch <= 'Z') ch = static_cast<char>(ch - 'A' + 'a');
    return out;
}

inline std::string lower_ascii(std::string_view text) {
    return fold_name(text);
}

// Remove a trailing auto-number suffix (" (N)") immediately before the final
// extension, matching ui_parity::numbered_filename's format.  A name without a
// real stem before the suffix is left alone: "(1).mp4" stays "(1).mp4".
inline std::string strip_numbered_suffix(std::string_view filename) {
    const std::string unchanged(filename);
    const size_t dot = filename.find_last_of('.');
    if (dot == std::string_view::npos || dot == 0 || dot + 1 >= filename.size())
        return unchanged;
    const std::string_view stem = filename.substr(0, dot);
    if (stem.size() < 4 || stem.back() != ')') return unchanged;
    const size_t open = stem.rfind(" (");
    if (open == std::string_view::npos || open == 0) return unchanged;
    if (open + 2 >= stem.size() - 1) return unchanged;  // at least one digit
    for (size_t i = open + 2; i + 1 < stem.size(); ++i)
        if (stem[i] < '0' || stem[i] > '9') return unchanged;
    return std::string(stem.substr(0, open)) +
           std::string(filename.substr(dot));
}

// Python refresh_wait._page_key: only http(s) URLs with a host are keys;
// scheme and authority are lower-cased, the path loses trailing slashes, the
// query is kept verbatim and the fragment is dropped.  Path case is kept
// (servers can be case sensitive).
inline std::string page_key(std::string_view raw) {
    size_t begin = 0, end = raw.size();
    auto is_space = [](char ch) {
        return ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n';
    };
    while (begin < end && is_space(raw[begin])) ++begin;
    while (end > begin && is_space(raw[end - 1])) --end;
    std::string url(raw.substr(begin, end - begin));
    size_t scheme_end = url.find("://");
    if (scheme_end == std::string::npos) return "";
    std::string scheme = lower_ascii(url.substr(0, scheme_end));
    if (scheme != "http" && scheme != "https") return "";
    std::string rest = url.substr(scheme_end + 3);
    if (size_t fragment = rest.find('#'); fragment != std::string::npos)
        rest.erase(fragment);
    size_t authority_end = rest.find_first_of("/?");
    std::string authority = rest.substr(0, authority_end);
    if (authority.empty()) return "";
    std::string path, query;
    if (authority_end != std::string::npos) {
        std::string tail = rest.substr(authority_end);
        if (tail[0] == '/') {
            size_t question = tail.find('?');
            path = tail.substr(0, question);
            if (question != std::string::npos) query = tail.substr(question);
        } else {
            query = tail;  // "?query" directly after the authority
        }
    }
    while (!path.empty() && path.back() == '/') path.pop_back();
    return scheme + "://" + lower_ascii(authority) + path + query;
}

// One capture row (or one manual Add URL submission) offered to a wait.
struct Offer {
    std::string filename;
    std::string tab_url;     // browser tab page, when reported
    std::string source_url;  // captured source page
    std::string referer;     // Referer header / HTTP referrer
    long long file_size = -1;  // -1: unknown
    long long row_id = 0;      // existing job id, 0 for an unsaved capture
    double created_at = 0;     // row timestamp, disambiguates a reused id
    bool manual = false;
};

// The single active wait owned by the UI.
struct Wait {
    long long task_id = 0;
    std::string page_key;
    std::string expected_filename;
    long long expected_size = 0;  // 0: unknown, never exact
    long long max_id = 0;         // newest job id when the wait started
    double max_created_at = 0;    // newest row timestamp at wait start
    bool active = false;
};

// Only ONE interactive wait may exist at a time.  The UI owns the token
// (Wait::active plus its window); this keeps the admission rule testable.
inline bool can_start(const Wait& wait) { return !wait.active; }

enum class Match { reject, different_page, uncertain, exact };

inline bool same_page(const Wait& wait, const Offer& offer) {
    if (!wait.active || wait.page_key.empty()) return false;
    return page_key(offer.tab_url) == wait.page_key ||
           page_key(offer.source_url) == wait.page_key ||
           page_key(offer.referer) == wait.page_key;
}

// A capture from ANOTHER page is still worth asking about when it plausibly
// belongs to the same file: the same (case-folded) name or the same known
// byte size.  Everything else is unrelated and stays a separate download.
inline bool same_file_details(const Wait& wait, std::string_view filename,
                              long long file_size) {
    const std::string name = fold_name(strip_numbered_suffix(filename));
    const std::string expected =
        fold_name(strip_numbered_suffix(wait.expected_filename));
    if (!name.empty() && !expected.empty() && name == expected) return true;
    return wait.expected_size > 0 && file_size == wait.expected_size;
}

inline bool same_file_family(const Wait& wait, const Offer& offer) {
    return same_file_details(wait, offer.filename, offer.file_size);
}

inline Match match(const Wait& wait, const Offer& offer) {
    // Rows that existed before the wait began are not candidates, even when
    // their page matches: the user is waiting for NEW data.  INTEGER PRIMARY
    // KEY can reuse a deleted maximum id, so a row at or below the id
    // watermark still counts when its created_at is newer than every row that
    // existed at wait start.
    if (offer.row_id > 0 && offer.row_id <= wait.max_id) {
        bool reused_newer = wait.max_created_at > 0 && offer.created_at > 0 &&
                            offer.created_at > wait.max_created_at;
        if (!reused_newer) return Match::reject;
    }
    if (!same_page(wait, offer)) {
        // A manual Add URL submission is explicitly initiated by the user; it
        // has no browser page, so the file details (or an empty wait page) are
        // what link it to the wait.
        if (offer.manual && (same_file_family(wait, offer) ||
                             wait.page_key.empty()))
            return Match::uncertain;
        if (same_file_family(wait, offer)) return Match::different_page;
        return Match::reject;
    }
    std::string name = fold_name(strip_numbered_suffix(offer.filename));
    std::string expected =
        fold_name(strip_numbered_suffix(wait.expected_filename));
    if (!name.empty() && !expected.empty() && name == expected &&
        wait.expected_size > 0 && offer.file_size >= 0 &&
        offer.file_size == wait.expected_size)
        return Match::exact;
    return Match::uncertain;
}

// Exact replacements are accepted without a prompt; every other plausible
// match (same page with other details, or another page with the same file)
// asks the user; unrelated captures are rejected and stay separate.
inline bool auto_accept(const Wait& wait, const Offer& offer) {
    return match(wait, offer) == Match::exact;
}

// A queued job that belongs to the waiting page must not auto-start before
// the wait has claimed or rejected it (advance_queue consults this).  Old
// jobs (id at or below max_id) are never reserved: they are the ones being
// refreshed.
inline bool reserve_from_auto_start(const Wait& wait, long long row_id,
                                    std::string_view source_url,
                                    std::string_view referer,
                                    std::string_view tab_url = {},
                                    std::string_view filename = {},
                                    long long file_size = -1) {
    if (!wait.active) return false;
    // The job being refreshed must stay parked for the whole wait: a queue
    // start or schedule tick may not launch it with the old link mid-refresh.
    if (row_id == wait.task_id) return true;
    // Other pre-existing jobs are not candidates for this wait.
    if (row_id <= wait.max_id) return false;
    if (page_key(source_url) == wait.page_key ||
        page_key(referer) == wait.page_key ||
        page_key(tab_url) == wait.page_key)
        return true;
    // A new capture from another page whose file details match the job being
    // refreshed may be its replacement: hold it for the user's Yes/No prompt
    // instead of letting it start (and overwrite the job) on its own.
    return same_file_details(wait, filename, file_size);
}

inline bool timeout_expired(unsigned long long started_ms,
                            unsigned long long now_ms,
                            unsigned long long timeout_ms = kTimeoutMs) {
    return now_ms >= started_ms && now_ms - started_ms >= timeout_ms;
}

}  // namespace refresh_wait
