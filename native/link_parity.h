#pragma once

// Standalone, UTF-8, C++17 helpers for the native link preview/refresh path.
// No Win32, networking, storage, or Python dependency. Inputs are untrusted.
// Integration (not yet wired into main.cpp):
//   inspect_link: resolve_filename({CD, final URL, original URL, MIME, ...});
//     Give the resolver the final redirected URL only if the HTTP request
//     actually completed; if a preview cannot read bytes, pass empty magic.
//   refresh_expired_link: discover_links(page, source), rank_links(...),
//     probe candidates (skip old URL; bound candidate count), then compare
//     the saved/probed representations with resume_decision(...).
// A fingerprint selects candidates; it NEVER authorizes reuse of partial bytes.
// RestartFromZero requires the caller to discard the partial and checkpoints
// before installing the new URL; on failure leave the old URL/state untouched.
// NoPartial still requires clearing orphaned segment checkpoints. Install the
// URL, validator, size, and reset offsets in one durable operation, only after
// the discard succeeds; never "preserve" on an unknown or missing validator.
// Resume can only be claimed after a matching validator AND length.
// Callers must still validate redirects, range responses, and If-Range on every
// transfer. URL safety here is syntactic, not a DNS/SSRF or redirect policy.
// Deliberate gaps versus Python: no OS-dependent mimetypes guesses, RFC 2047
// legacy header-word repair, or full Unicode NFKC; relative links are not
// expanded (the live core/linkrefresh.py also discovers absolute links only).

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <limits>
#include <regex>
#include <string>
#include <string_view>
#include <unordered_set>
#include <utility>
#include <vector>

namespace link_parity {

struct FilenameInput {
    std::string content_disposition;
    std::string final_url;
    std::string original_url;
    std::string content_type;
    std::string preferred;
    std::string first_bytes;
};

struct Link {
    std::string url;
    std::string source;
    int quality = 9;
};

struct Representation {
    std::string etag;
    std::string last_modified;
    std::uint64_t size = 0; // 0 means unknown
};

enum class ResumeDecision { NoPartial, Resume, RestartFromZero };

namespace detail {
inline char lower(char c) {
    return c >= 'A' && c <= 'Z' ? char(c + ('a' - 'A')) : c;
}
inline std::string lowercase(std::string s) {
    for (auto& c : s) c = lower(c);
    return s;
}
inline std::string trim(std::string_view s) {
    while (!s.empty() && (s.front() == ' ' || s.front() == '\t')) s.remove_prefix(1);
    while (!s.empty() && (s.back() == ' ' || s.back() == '\t')) s.remove_suffix(1);
    return std::string(s);
}
inline bool starts(std::string_view s, std::string_view prefix) {
    return s.size() >= prefix.size() && s.substr(0, prefix.size()) == prefix;
}
inline bool starts_ci(std::string_view s, std::string_view prefix) {
    if (s.size() < prefix.size()) return false;
    for (size_t i = 0; i < prefix.size(); ++i)
        if (lower(s[i]) != lower(prefix[i])) return false;
    return true;
}
inline bool is_hex(char c) {
    return (c >= '0' && c <= '9') || (lower(c) >= 'a' && lower(c) <= 'f');
}
inline int hex(char c) {
    return c >= '0' && c <= '9' ? c - '0' : lower(c) - 'a' + 10;
}
inline bool percent_decode(std::string_view s, std::string& out, bool strict = true) {
    out.clear();
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] != '%') { out.push_back(s[i]); continue; }
        if (i + 2 >= s.size() || !is_hex(s[i + 1]) || !is_hex(s[i + 2])) {
            if (strict) return false;
            out.push_back('%');
            continue;
        }
        out.push_back(char(hex(s[i + 1]) * 16 + hex(s[i + 2])));
        i += 2;
    }
    return true;
}
inline void append_utf8(std::string& out, std::uint32_t cp) {
    if (cp <= 0x7f) out.push_back(char(cp));
    else if (cp <= 0x7ff) {
        out.push_back(char(0xc0 | (cp >> 6)));
        out.push_back(char(0x80 | (cp & 63)));
    } else if (cp <= 0xffff) {
        out.push_back(char(0xe0 | (cp >> 12)));
        out.push_back(char(0x80 | ((cp >> 6) & 63)));
        out.push_back(char(0x80 | (cp & 63)));
    } else {
        out.push_back(char(0xf0 | (cp >> 18)));
        out.push_back(char(0x80 | ((cp >> 12) & 63)));
        out.push_back(char(0x80 | ((cp >> 6) & 63)));
        out.push_back(char(0x80 | (cp & 63)));
    }
}
inline bool next_utf8(std::string_view s, size_t& i, std::uint32_t& cp) {
    unsigned char a = static_cast<unsigned char>(s[i]);
    if (a < 128) { cp = a; ++i; return true; }
    int n = a >= 0xc2 && a <= 0xdf ? 2 :
            a >= 0xe0 && a <= 0xef ? 3 :
            a >= 0xf0 && a <= 0xf4 ? 4 : 0;
    if (!n || i + size_t(n) > s.size()) { ++i; return false; }
    cp = a & ((1 << (7 - n)) - 1);
    for (int j = 1; j < n; ++j) {
        unsigned char b = static_cast<unsigned char>(s[i + j]);
        if ((b & 0xc0) != 0x80) { ++i; return false; }
        cp = (cp << 6) | (b & 63);
    }
    i += n;
    if (cp < (n == 2 ? 0x80u : n == 3 ? 0x800u : 0x10000u) ||
        cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return false;
    return true;
}
inline bool valid_utf8(std::string_view s) {
    for (size_t i = 0; i < s.size();) {
        std::uint32_t cp;
        if (!next_utf8(s, i, cp)) return false;
    }
    return true;
}
inline std::string latin1_utf8(std::string_view bytes) {
    std::string out;
    for (unsigned char c : bytes) append_utf8(out, c);
    return out;
}
inline bool ext_value(std::string_view value, std::string& out) {
    size_t first = value.find('\'');
    if (first == value.npos) return false;
    size_t second = value.find('\'', first + 1);
    if (second == value.npos) return false;
    std::string charset = lowercase(trim(value.substr(0, first)));
    std::string bytes;
    if (!percent_decode(value.substr(second + 1), bytes) || bytes.empty()) return false;
    if (charset == "utf-8" || charset == "utf8") {
        if (!valid_utf8(bytes)) return false;
        out = bytes;
    } else if (charset == "iso-8859-1" || charset == "latin-1") {
        out = latin1_utf8(bytes);
    } else if (charset == "us-ascii") {
        if (std::any_of(bytes.begin(), bytes.end(), [](unsigned char c) { return c >= 128; }))
            return false;
        out = bytes;
    } else return false;
    return true;
}
// Consume semicolon-delimited parameters, respecting quoted semicolons and
// backslash-escaped quotes. A malformed quoted parameter cannot swallow later
// parameters or be interpreted as a valid filename.
inline std::vector<std::pair<std::string, std::string>> parameters(std::string_view s) {
    std::vector<std::pair<std::string, std::string>> result;
    size_t pos = s.find(';');
    while (pos != s.npos && result.size() < 64) {
        ++pos;
        while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t')) ++pos;
        size_t key_start = pos;
        while (pos < s.size() && s[pos] != '=' && s[pos] != ';') ++pos;
        if (pos == s.size()) break;
        if (s[pos] == ';') continue;
        std::string key = lowercase(trim(s.substr(key_start, pos - key_start)));
        ++pos;
        while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t')) ++pos;
        std::string value;
        bool good = true;
        if (pos < s.size() && s[pos] == '"') {
            ++pos;
            bool closed = false;
            while (pos < s.size()) {
                char c = s[pos++];
                if (c == '"') { closed = true; break; }
                if (c == '\\' && pos < s.size()) c = s[pos++];
                value.push_back(c);
            }
            good = closed;
            while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t')) ++pos;
            if (pos < s.size() && s[pos] != ';') good = false;
            pos = s.find(';', pos);
        } else {
            size_t end = s.find(';', pos);
            value = trim(s.substr(pos, end == s.npos ? s.npos : end - pos));
            pos = end;
        }
        if (good && !key.empty() && !value.empty())
            result.emplace_back(std::move(key), std::move(value));
    }
    return result;
}
inline std::string path_from_url(std::string_view url) {
    size_t scheme = url.find("://");
    if (scheme == url.npos) return {};
    size_t slash = url.find_first_of("/?#", scheme + 3);
    if (slash == url.npos || url[slash] != '/') return {};
    size_t end = url.find_first_of("?#", slash);
    return std::string(url.substr(slash, end == url.npos ? end : end - slash));
}
inline bool base64url(std::string_view s, std::string& out) {
    if (s.empty() || s.size() > 8192) return false;
    size_t length = s.find('=');
    if (length == s.npos) length = s.size();
    if (length % 4 == 1 || s.size() - length > 2) return false;
    for (size_t i = length; i < s.size(); ++i) if (s[i] != '=') return false;
    out.clear();
    unsigned int accumulator = 0;
    int bits = 0;
    for (size_t i = 0; i < length; ++i) {
        char c = s[i];
        int v = c >= 'A' && c <= 'Z' ? c - 'A' :
                c >= 'a' && c <= 'z' ? c - 'a' + 26 :
                c >= '0' && c <= '9' ? c - '0' + 52 :
                c == '-' ? 62 : c == '_' ? 63 : -1;
        if (v < 0) return false;
        accumulator = (accumulator << 6) | unsigned(v);
        bits += 6;
        if (bits >= 8) { bits -= 8; out.push_back(char((accumulator >> bits) & 255)); }
    }
    return bits == 0 || (accumulator & ((1u << bits) - 1)) == 0;
}
inline bool ipv6(std::string_view address) {
    // RFC 4291 hexadecimal groups and a single :: compression. Zone IDs
    // and IPv4-embedded suffixes are deliberately not accepted here.
    if (address.empty()) return false;
    int groups = 0;
    bool compressed = false;
    size_t pos = 0;
    if (starts(address, "::")) { compressed = true; pos = 2; }
    else if (address.front() == ':') return false;
    while (pos < address.size()) {
        size_t end = address.find(':', pos);
        std::string_view group = address.substr(pos, end == address.npos ? end : end - pos);
        if (group.empty() || group.size() > 4) return false;
        for (char c : group) if (!is_hex(c)) return false;
        ++groups;
        if (end == address.npos) break;
        pos = end + 1;
        if (pos < address.size() && address[pos] == ':') {
            if (compressed) return false;
            compressed = true;
            ++pos;
        }
        if (pos == address.size() && !compressed) return false;
    }
    return compressed ? groups < 8 : groups == 8;
}
inline void replace_all(std::string& s, std::string_view from, std::string_view to) {
    size_t pos = 0;
    while ((pos = s.find(from, pos)) != s.npos) {
        s.replace(pos, from.size(), to);
        pos += to.size();
    }
}
inline std::string unescape_html(std::string_view s) {
    std::string out;
    for (size_t i = 0; i < s.size();) {
        if (s[i] == '&') {
            size_t end = s.find(';', i + 1);
            if (end != s.npos && end - i <= 12) {
                std::string entity = lowercase(std::string(s.substr(i + 1, end - i - 1)));
                std::uint32_t cp = 0;
                bool known = true;
                if (entity == "amp") cp = '&';
                else if (entity == "quot") cp = '"';
                else if (entity == "apos" || entity == "#39") cp = '\'';
                else if (entity == "lt") cp = '<';
                else if (entity == "gt") cp = '>';
                else if (entity.size() > 1 && entity[0] == '#') {
                    bool hex_mode = entity.size() > 2 && entity[1] == 'x';
                    size_t p = hex_mode ? 2 : 1;
                    if (p == entity.size()) known = false;
                    for (; known && p < entity.size(); ++p) {
                        char c = entity[p];
                        if (hex_mode ? !is_hex(c) : (c < '0' || c > '9')) {
                            known = false; break;
                        }
                        unsigned int v = hex_mode ? unsigned(hex(c)) : unsigned(c - '0');
                        if (cp > (0x10ffffu - v) / (hex_mode ? 16u : 10u))
                            { known = false; break; }
                        cp = cp * (hex_mode ? 16u : 10u) + v;
                    }
                    if (!cp || (cp >= 0xd800 && cp <= 0xdfff)) known = false;
                } else known = false;
                if (known) { append_utf8(out, cp); i = end + 1; continue; }
            }
        }
        out.push_back(s[i++]);
    }
    return out;
}
inline std::string clean_link(std::string s) {
    replace_all(s, "\\/", "/");
    replace_all(s, "\\u0026", "&");
    replace_all(s, "\\u002F", "/");
    s = unescape_html(s);
    while (!s.empty() && (s.back() == '\'' || s.back() == ',' ||
                           s.back() == ')' || s.back() == ';')) s.pop_back();
    return s;
}
inline int quality(std::string_view source) {
    if (source == "video_url") return 0;
    if (source == "video_alt_url") return 1;
    if (source == "video_alt_url2") return 2;
    if (source == "video_hd_url") return 3;
    if (source == "download_url") return 4;
    if (source == "file_url") return 5;
    if (source == "tag") return 6;
    if (source == "bare") return 7;
    return 9;
}
} // namespace detail

// Reject malformed authorities, credentials, non-HTTP schemes, controls,
// whitespace, backslashes, invalid percent escapes and oversized URLs.
// Literal localhost/IP addresses are deliberately allowed for local downloads;
// a network client must enforce its own address/redirect policy.
inline bool safe_http_url(std::string_view url) {
    if (url.size() > 4096 || url.empty() || !detail::valid_utf8(url)) return false;
    for (unsigned char c : url)
        if (c <= 0x20 || c == 0x7f || c == '\\') return false;
    size_t begin = detail::starts_ci(url, "https://") ? 8 :
                   detail::starts_ci(url, "http://") ? 7 : 0;
    if (!begin) return false;
    size_t end = url.find_first_of("/?#", begin);
    std::string_view authority = url.substr(begin, end == url.npos ? end : end - begin);
    if (authority.empty() || authority.find('@') != authority.npos) return false;
    std::string_view host = authority;
    if (host.front() == '[') {
        size_t close = host.find(']');
        if (close == host.npos || close == 1) return false;
        std::string_view literal = host.substr(1, close - 1);
        if (!detail::ipv6(literal)) return false;
        host.remove_prefix(close + 1);
        if (!host.empty() && host.front() != ':') return false;
    } else {
        size_t colon = host.find(':');
        std::string_view name = host.substr(0, colon);
        if (name.empty() || name.front() == '.' || name.back() == '.' ||
            name.front() == '-' || name.back() == '-') return false;
        for (unsigned char c : name)
            if (!std::isalnum(c) && c != '.' && c != '-') return false;
        host = colon == host.npos ? std::string_view{} : host.substr(colon);
    }
    if (!host.empty()) {
        if (host.front() != ':' || host.size() < 2 || host.size() > 6) return false;
        unsigned port = 0;
        for (size_t i = 1; i < host.size(); ++i) {
            if (host[i] < '0' || host[i] > '9') return false;
            port = port * 10 + unsigned(host[i] - '0');
        }
        if (!port || port > 65535) return false;
    }
    for (size_t i = begin; i < url.size(); ++i)
        if (url[i] == '%') {
            if (i + 2 >= url.size() || !detail::is_hex(url[i + 1]) ||
                !detail::is_hex(url[i + 2])) return false;
            int byte = detail::hex(url[i + 1]) * 16 + detail::hex(url[i + 2]);
            if (byte < 32 || byte == 127) return false;
            i += 2;
        }
    return true;
}

// All names are UTF-8. This intentionally strips the final path component
// AFTER percent decoding (including encoded separators), limits by Unicode
// scalar values, and never returns a Windows device name. Not full Unicode
// NFKC; fullwidth ASCII and ideographic space are folded for common attacks.
inline std::string safe_filename(std::string_view raw, size_t max_len = 180) {
    std::string value(raw);
    for (int pass = 0; pass < 4 && value.find('%') != value.npos; ++pass) {
        std::string decoded;
        detail::percent_decode(value, decoded, false);
        if (decoded == value) break;
        value = std::move(decoded);
    }
    std::string normalized;
    for (size_t i = 0; i < value.size();) {
        std::uint32_t cp;
        if (!detail::next_utf8(value, i, cp)) { normalized.push_back('_'); continue; }
        if (cp >= 0xff01 && cp <= 0xff5e) cp -= 0xfee0;
        if (cp == 0x3000) cp = ' ';
        detail::append_utf8(normalized, cp);
    }
    size_t slash = normalized.find_last_of("/\\");
    if (slash != normalized.npos) normalized.erase(0, slash + 1);
    std::string out;
    bool pending_space = false;
    size_t count = 0;
    for (size_t i = 0; i < normalized.size() && count < max_len;) {
        std::uint32_t cp;
        detail::next_utf8(normalized, i, cp);
        if (cp == ' ' || (cp >= '\t' && cp <= '\r')) {
            if (!out.empty()) pending_space = true;
            continue;
        }
        if (pending_space && count + 1 < max_len) { out += ' '; ++count; }
        pending_space = false;
        if (cp < 32 || cp == 127 || cp == 0x85 || (cp >= 0x80 && cp <= 0x9f) ||
            (cp >= 0x202a && cp <= 0x202e) ||
            (cp >= 0x2066 && cp <= 0x2069) ||
            cp == '<' || cp == '>' || cp == ':' || cp == '"' || cp == '/' ||
            cp == '\\' || cp == '|' || cp == '?' || cp == '*')
            cp = '_';
        detail::append_utf8(out, cp);
        ++count;
    }
    while (!out.empty() && (out.front() == ' ' || out.front() == '.')) out.erase(0, 1);
    while (!out.empty() && (out.back() == ' ' || out.back() == '.')) out.pop_back();
    if (out.empty()) return "download";
    std::string stem = detail::lowercase(out.substr(0, out.find('.')));
    bool reserved = stem == "con" || stem == "prn" || stem == "aux" || stem == "nul" ||
        (stem.size() == 4 && (stem.substr(0, 3) == "com" ||
                              stem.substr(0, 3) == "lpt") &&
         stem[3] >= '1' && stem[3] <= '9');
    if (reserved) {
        // The device guard must not undo the scalar-count limit.
        if (count >= max_len && !out.empty()) {
            size_t last = out.size() - 1;
            while (last > 0 && (static_cast<unsigned char>(out[last]) & 0xc0) == 0x80)
                --last;
            out.resize(last);
        }
        out.insert(0, "_");
    }
    return out;
}

inline std::string content_disposition_filename(std::string_view header) {
    if (header.size() > 8192) return {};
    std::string plain, extended, decoded;
    for (const auto& param : detail::parameters(header)) {
        if (param.first == "filename*" && detail::ext_value(param.second, decoded))
            extended = decoded;
        if (param.first == "filename") plain = param.second;
    }
    if (extended.empty() && plain.empty()) return {};
    if (extended.empty() && !detail::valid_utf8(plain))
        plain = detail::latin1_utf8(plain);
    return safe_filename(extended.empty() ? plain : extended);
}

inline std::string filename_from_url(std::string_view url) {
    std::string path = detail::path_from_url(url);
    while (!path.empty() && path.back() == '/') path.pop_back();
    if (path.empty()) return {};
    return safe_filename(path.substr(path.find_last_of('/') + 1));
}

inline std::string mime_extension(std::string_view content_type) {
    std::string mime = detail::lowercase(detail::trim(content_type.substr(0, content_type.find(';'))));
    static const std::pair<std::string_view, std::string_view> known[] = {
        {"application/pdf", ".pdf"}, {"application/zip", ".zip"},
        {"application/x-zip-compressed", ".zip"}, {"application/x-7z-compressed", ".7z"},
        {"application/x-rar-compressed", ".rar"}, {"application/gzip", ".gz"},
        {"application/json", ".json"}, {"application/xml", ".xml"},
        {"text/csv", ".csv"}, {"text/plain", ".txt"}, {"text/html", ".html"},
        {"image/jpeg", ".jpg"}, {"image/png", ".png"}, {"image/gif", ".gif"},
        {"image/webp", ".webp"}, {"audio/mpeg", ".mp3"}, {"audio/mp4", ".m4a"},
        {"audio/ogg", ".ogg"}, {"audio/flac", ".flac"}, {"audio/wav", ".wav"},
        {"video/mp4", ".mp4"}, {"video/webm", ".webm"},
        {"video/x-matroska", ".mkv"}, {"video/quicktime", ".mov"},
        {"application/octet-stream", ".bin"},
        {"application/vnd.apple.mpegurl", ".m3u8"},
        {"application/x-mpegurl", ".m3u8"}, {"application/dash+xml", ".mpd"},
    };
    for (auto [key, ext] : known) if (mime == key) return std::string(ext);
    return {};
}

inline std::string magic_extension(std::string_view bytes) {
    static const std::pair<std::string_view, std::string_view> signatures[] = {
        {"%PDF-", ".pdf"}, {"PK\x03\x04", ".zip"}, {"\x1f\x8b", ".gz"},
        {"7z\xbc\xaf\x27\x1c", ".7z"}, {"Rar!\x1a\x07", ".rar"},
        {"\x89PNG\r\n\x1a\n", ".png"}, {"\xff\xd8\xff", ".jpg"},
        {"GIF87a", ".gif"}, {"GIF89a", ".gif"}, {"MZ", ".exe"},
        {"#EXTM3U", ".m3u8"}, {"ID3", ".mp3"}, {"OggS", ".ogg"},
        {"fLaC", ".flac"},
    };
    for (auto [sig, ext] : signatures)
        if (detail::starts(bytes, sig)) return std::string(ext);
    if (bytes.size() >= 12 && bytes.substr(4, 4) == "ftyp") return ".mp4";
    if (bytes.size() >= 12 && bytes.substr(0, 4) == "RIFF" &&
        bytes.substr(8, 4) == "WAVE") return ".wav";
    return {};
}

inline std::string resolve_filename(const FilenameInput& input) {
    if (!input.preferred.empty()) return safe_filename(input.preferred);
    std::string name = content_disposition_filename(input.content_disposition);
    if (name.empty()) name = filename_from_url(input.final_url);
    if (name.empty()) name = filename_from_url(input.original_url);
    if (name.empty()) name = "download";
    if (name.find('.', 1) == name.npos) {
        std::string ext = mime_extension(input.content_type);
        if (ext.empty()) ext = magic_extension(input.first_bytes);
        name += ext;
    }
    return safe_filename(name);
}

// ---- Shared download-name resolution (captures / Add URL / preparation) ---
// Older `resolve_filename` above is the Python-reference pipeline and is kept
// intact. Downloads use `resolve_download_filename` so all three paths agree.

inline bool has_media_extension(std::string_view name) {
    static const std::string_view media[] = {
        ".mp4", ".m4v", ".webm", ".mkv", ".mov", ".avi", ".flv", ".ts",
        ".m3u8", ".mpd", ".mp3", ".m4a", ".aac", ".ogg", ".flac", ".wav",
        ".wma", ".3gp", ".mpeg", ".mpg"};
    std::string lower = detail::lowercase(std::string(name));
    for (std::string_view ext : media)
        if (lower.size() >= ext.size() &&
            lower.compare(lower.size() - ext.size(), ext.size(), ext) == 0)
            return true;
    return false;
}

inline bool has_script_extension(std::string_view name) {
    static const std::string_view scripts[] = {
        ".php", ".asp", ".aspx", ".jsp", ".cgi", ".cfm"};
    std::string lower = detail::lowercase(std::string(name));
    for (std::string_view ext : scripts)
        if (lower.size() >= ext.size() &&
            lower.compare(lower.size() - ext.size(), ext.size(), ext) == 0)
            return true;
    return false;
}

// KVS signed links end in remote_control.php?...&file=/storage/.../4687.mp4.
// A server-side script extension must never win over a media MIME type.
inline std::string replace_script_extension(std::string name,
                                            std::string_view content_type) {
    if (!has_script_extension(name)) return name;
    std::string mime = detail::lowercase(detail::trim(
        content_type.substr(0, content_type.find(';'))));
    if (!detail::starts(mime, "video/") && !detail::starts(mime, "audio/"))
        return name;
    std::string ext = mime_extension(mime);
    if (ext.empty()) ext = ".bin";
    size_t dot = name.find_last_of('.');
    return name.substr(0, dot) + ext;
}

// A basename from file=/filename=/name= in the query, URL-decoded first so an
// encoded path (%2Fstorage%2F...%2F4687.mp4) still yields just 4687.mp4.
inline std::string query_param_filename(std::string_view url) {
    size_t q = url.find('?');
    if (q == url.npos) return {};
    std::string_view query = url.substr(q + 1);
    if (auto hash = query.find('#'); hash != query.npos) query = query.substr(0, hash);
    size_t pos = 0;
    while (pos <= query.size()) {
        size_t end = query.find('&', pos);
        std::string_view item = query.substr(
            pos, end == query.npos ? query.npos : end - pos);
        size_t eq = item.find('=');
        if (eq != item.npos) {
            std::string key, val;
            if (detail::percent_decode(item.substr(0, eq), key) &&
                detail::percent_decode(item.substr(eq + 1), val)) {
                std::string lower_key = detail::lowercase(key);
                if ((lower_key == "file" || lower_key == "filename" ||
                     lower_key == "name") && !val.empty()) {
                    size_t slash = val.find_last_of("/\\");
                    std::string base = slash == std::string::npos
                        ? val : val.substr(slash + 1);
                    std::string name = safe_filename(base);
                    if (!name.empty() && name != "download") return name;
                }
            }
        }
        if (end == query.npos) break;
        pos = end + 1;
    }
    return {};
}

// A server-minted opaque stem (a long hex digest, or a long single-token
// base64-ish segment with no word breaks) carries no human name: a
// Content-Disposition or URL path segment of that shape is a storage key,
// not a title. Such names lose to a real page title below; they remain the
// fallback when no title exists.
inline bool opaque_stem(std::string_view name) {
    std::string_view stem = name;
    if (size_t dot = stem.find_last_of('.'); dot != std::string_view::npos)
        stem = stem.substr(0, dot);
    {
        std::string lower_stem = detail::lowercase(std::string(stem));
        for (const char* generic :
             {"remote_control", "get_file", "download", "index", "default"})
            if (lower_stem == generic) return true;
    }
    if (stem.size() < 32) return false;
    bool hex = true;
    bool token = true;
    for (char c : stem) {
        char l = detail::lower(c);
        hex = hex && ((l >= '0' && l <= '9') || (l >= 'a' && l <= 'f'));
        token = token && ((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
                          (c >= 'A' && c <= 'Z') || c == '-' || c == '_');
    }
    // Generic script-endpoint stems (checked above, regardless of length)
    // are not human names either: they are what the final-URL fallback
    // produces for a signed script link whose real name lives in the query.
    // A title never overrides a human Content-Disposition/URL/query name in
    // the resolver, so this only lets the title fill a generic name.
    return hex || (token && stem.size() >= 64);
}

// Automatic-name precedence:
//   1. Content-Disposition (filename* then filename), unless opaque
//   2. media-extension last path segment of the ORIGINAL (pre-redirect) URL,
//      unless opaque
//   3. basename of file=/filename=/name= in the query (URL-decoded)
//   4. page/tab title + MIME extension (a `|` title separator becomes `-`)
//   5. existing fallbacks (final URL, magic bytes, "download")
// An explicit `preferred` (user-chosen) name is returned unchanged.
inline std::string resolve_download_filename(
        const FilenameInput& input, std::string_view page_title = {}) {
    if (!input.preferred.empty()) return safe_filename(input.preferred);
    std::string name = content_disposition_filename(input.content_disposition);
    if (!name.empty() && opaque_stem(name)) name.clear();
    if (name.empty()) {
        std::string original = filename_from_url(input.original_url);
        if (has_media_extension(original) && !opaque_stem(original))
            name = original;
    }
    if (name.empty()) name = query_param_filename(input.original_url);
    if (name.empty()) name = query_param_filename(input.final_url);
    if (!name.empty() && opaque_stem(name)) name.clear();
    if (name.empty() && !page_title.empty()) {
        std::string titled(page_title);
        detail::replace_all(titled, "|", "-");
        std::string title = safe_filename(titled);
        if (!title.empty() && title != "download")
            name = title + mime_extension(input.content_type);
    }
    if (name.empty()) name = filename_from_url(input.final_url);
    if (name.empty()) name = "download";
    if (name.find('.', 1) == name.npos) {
        std::string ext = mime_extension(input.content_type);
        if (ext.empty()) ext = magic_extension(input.first_bytes);
        name += ext;
    }
    return replace_script_extension(safe_filename(name), input.content_type);
}

inline std::string decode_token(std::string_view url) {
    size_t question = url.find('?');
    if (question == url.npos) return {};
    size_t fragment = url.find('#', question + 1);
    std::string_view query = url.substr(question + 1,
        fragment == url.npos ? fragment : fragment - question - 1);
    while (!query.empty()) {
        size_t amp = query.find('&');
        std::string_view item = query.substr(0, amp);
        size_t eq = item.find('=');
        std::string key, token, decoded;
        if (eq != item.npos && detail::percent_decode(item.substr(0, eq), key) &&
            key == "acctoken" &&
            detail::percent_decode(item.substr(eq + 1), token) &&
            detail::base64url(token, decoded)) {
            std::string identity = decoded.substr(0, decoded.find('|'));
            if (detail::valid_utf8(identity) && !identity.empty() &&
                std::all_of(identity.begin(), identity.end(),
                    [](unsigned char c) { return c >= 32 && c != 127; }))
                return identity;
        }
        if (amp == query.npos) break;
        query.remove_prefix(amp + 1);
    }
    return {};
}

inline std::string fingerprint(std::string_view url) {
    std::string identity = decode_token(url);
    if (!identity.empty()) return identity;
    std::string path = detail::path_from_url(url);
    size_t slash = path.find_last_of('/');
    std::string stem = path.substr(slash == path.npos ? 0 : slash + 1);
    std::string lower = detail::lowercase(stem);
    // Only a media extension at the END identifies the resource.  A thumbnail
    // such as "IMG_3188.MP4.png" must not fingerprint as the video it belongs
    // to: trimming from the first ".mp4" made a poster image an "exact"
    // refresh replacement for the media link and overwrote the partial.
    for (const char* ext : {".mp4", ".webm", ".mkv", ".m3u8", ".mpd"}) {
        const size_t length = std::char_traits<char>::length(ext);
        if (lower.size() > length &&
            lower.compare(lower.size() - length, length, ext) == 0) {
            stem.resize(stem.size() - length);
            break;
        }
    }
    return stem;
}

// The refresh wait must not compare signed final URLs (they differ every
// request). Two URLs are the same resource when their fingerprints match; the
// caller still requires the expected size/validator before accepting bytes.
inline bool same_resource_candidate(std::string_view durable,
                                    std::string_view candidate) {
    std::string a = fingerprint(durable), b = fingerprint(candidate);
    return !a.empty() && a == b;
}

// Coarse media class used to reject a refreshed candidate that is plainly a
// different kind of object (the video's poster thumbnail, an HTML error
// page) even when its URL stem or byte count happens to look familiar.
enum class MediaClass { unknown, video, audio, image, text, other };

inline MediaClass media_class_from_mime(std::string_view raw) {
    std::string mime = detail::lowercase(detail::trim(
        std::string(raw.substr(0, raw.find(';')))));
    if (mime.empty()) return MediaClass::unknown;
    if (detail::starts(mime, "video/") ||
        mime.find("mpegurl") != std::string::npos ||
        mime.find("dash+xml") != std::string::npos) return MediaClass::video;
    if (detail::starts(mime, "audio/")) return MediaClass::audio;
    if (detail::starts(mime, "image/")) return MediaClass::image;
    if (detail::starts(mime, "text/") || mime == "application/json" ||
        mime == "application/xml" ||
        mime.find("javascript") != std::string::npos) return MediaClass::text;
    if (mime == "application/octet-stream" ||
        mime == "binary/octet-stream") return MediaClass::unknown;
    return MediaClass::other;
}

inline MediaClass media_class_from_name(std::string_view raw) {
    std::string name = detail::lowercase(std::string(raw));
    if (size_t query = name.find_first_of("?#"); query != std::string::npos)
        name.resize(query);
    size_t slash = name.find_last_of("/\\");
    if (slash != std::string::npos) name.erase(0, slash + 1);
    size_t dot = name.find_last_of('.');
    if (dot == std::string::npos) return MediaClass::unknown;
    std::string ext = name.substr(dot + 1);
    for (const char* value : {"mp4", "webm", "mkv", "mov", "avi", "flv",
                              "m4v", "ts", "m3u8", "mpd"})
        if (ext == value) return MediaClass::video;
    for (const char* value : {"mp3", "m4a", "wav", "ogg", "flac", "aac",
                              "opus"})
        if (ext == value) return MediaClass::audio;
    for (const char* value : {"png", "jpg", "jpeg", "gif", "webp", "bmp",
                              "ico", "avif", "svg"})
        if (ext == value) return MediaClass::image;
    for (const char* value : {"html", "htm", "txt", "json", "xml", "js",
                              "css"})
        if (ext == value) return MediaClass::text;
    return MediaClass::other;
}

// Unknown on either side is "cannot prove they differ": never reject on a
// missing signal.  A known class must agree exactly.
inline bool compatible_media_class(MediaClass expected, MediaClass candidate) {
    if (expected == MediaClass::unknown || candidate == MediaClass::unknown)
        return true;
    return expected == candidate;
}

inline bool media_hint(std::string_view url) {
    std::string path = detail::lowercase(detail::path_from_url(url));
    for (const char* hint : {".mp4", ".webm", ".mkv", ".m3u8", ".mpd",
                             "/get_file/", "remote_control.php"})
        if (path.find(hint) != path.npos) return true;
    return false;
}

inline std::vector<Link> discover_links(std::string_view page, std::string_view base_url = {}) {
    // Like the Python module, only absolute HTTP(S) media links are discovered.
    // base_url is retained for API parity; do not turn arbitrary relative links
    // into trusted destinations. Bound scanning of untrusted pages.
    (void)base_url;
    std::string text(page.substr(0, 4 * 1024 * 1024));
    detail::replace_all(text, "\\u0026", "&");
    detail::replace_all(text, "\\u002F", "/");
    detail::replace_all(text, "\\/", "/");
    static const std::regex js(
        R"xx((video_alt_url2|video_alt_url|video_url|video_hd_url|download_url|file_url)\s*[:=]\s*(['"])(https?://[^'"]*)\2)xx",
        std::regex_constants::icase);
    static const std::regex attr(
        R"xx((src|href|data-video|data-url|data-file)\s*=\s*(['"])(https?://[^'"]*)\2)xx",
        std::regex_constants::icase);
    std::vector<Link> found;
    std::unordered_set<std::string> seen;
    auto add = [&](std::string url, std::string source, bool trusted) {
        url = detail::clean_link(std::move(url));
        if (!safe_http_url(url) || (!trusted && !media_hint(url))) return;
        if (seen.insert(url).second) {
            int priority = detail::quality(source);
            found.push_back({std::move(url), std::move(source), priority});
        }
    };
    for (std::sregex_iterator it(text.begin(), text.end(), js), end; it != end; ++it)
        add((*it)[3], detail::lowercase((*it)[1]), true);
    for (std::sregex_iterator it(text.begin(), text.end(), attr), end; it != end; ++it)
        add((*it)[3], "tag", false);
    for (size_t i = 0; i < text.size();) {
        if (!detail::starts_ci(std::string_view(text).substr(i), "http://") &&
            !detail::starts_ci(std::string_view(text).substr(i), "https://")) { ++i; continue; }
        size_t end = i;
        while (end < text.size() && text[end] != ' ' && text[end] != '\t' &&
               text[end] != '\r' && text[end] != '\n' && text[end] != '"' &&
               text[end] != '\'' && text[end] != '<' && text[end] != '>' &&
               text[end] != '\\' && text[end] != ')') ++end;
        add(text.substr(i, end - i), "bare", false);
        i = std::max(i + 1, end);
    }
    std::sort(found.begin(), found.end(), [](const Link& a, const Link& b) {
        return a.quality == b.quality ? a.url < b.url : a.quality < b.quality;
    });
    return found;
}

inline std::vector<Link> rank_links(std::vector<Link> links,
                                    std::string_view expected_fingerprint = {}) {
    if (!expected_fingerprint.empty())
        std::sort(links.begin(), links.end(), [&](const Link& a, const Link& b) {
            bool am = fingerprint(a.url) == expected_fingerprint;
            bool bm = fingerprint(b.url) == expected_fingerprint;
            if (am != bm) return am;
            return a.quality == b.quality ? a.url < b.url : a.quality < b.quality;
        });
    return links;
}

inline ResumeDecision resume_decision(const Representation& saved,
                                      const Representation& probed,
                                      bool partial_present) {
    if (!partial_present) return ResumeDecision::NoPartial;
    // Missing or changed lengths cannot prove that old bytes belong to the
    // replacement representation, even when its URL/fingerprint matches.
    if (!saved.size || !probed.size || saved.size != probed.size)
        return ResumeDecision::RestartFromZero;
    std::string old_etag = detail::trim(saved.etag);
    std::string new_etag = detail::trim(probed.etag);
    if (!old_etag.empty() || !new_etag.empty()) {
        if (old_etag.empty() || new_etag.empty() ||
            detail::starts_ci(old_etag, "W/") || detail::starts_ci(new_etag, "W/") ||
            old_etag != new_etag) return ResumeDecision::RestartFromZero;
        return ResumeDecision::Resume;
    }
    std::string old_lm = detail::trim(saved.last_modified);
    std::string new_lm = detail::trim(probed.last_modified);
    if (!old_lm.empty() && old_lm == new_lm) return ResumeDecision::Resume;
    return ResumeDecision::RestartFromZero;
}

} // namespace link_parity
