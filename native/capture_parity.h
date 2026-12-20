#pragma once

// Standalone, opt-in helpers for the *preview* host. No registration, I/O,
// DNS lookup, downloads, credential logging or changes to com.mydm.host.
// app/capture.py and app/ipc.py are the live contract; stricter checks here
// reject ambiguous URLs and header injection instead of attempting to repair it.
#include "json.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <iterator>
#include <limits>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace capture_parity {

inline std::string lower(std::string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = char(c + ('a' - 'A'));
    return s;
}
inline std::string trim(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}
inline std::string value(const Json& j, const char* key) {
    const Json* v = j.get(key);
    return v && v->type == Json::Type::string ? v->text : "";
}
inline std::string first(const Json& j, const char* a, const char* b) {
    std::string v = value(j, a);
    return v.empty() ? value(j, b) : v;
}
inline std::string clip(const std::string& s, size_t limit) {
    // Do not cut a UTF-8 sequence in half (limits in Python are characters).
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
inline std::string filename(const std::string& raw) {
    std::string out;
    for (unsigned char c : raw) {
        // Python clean_filename replaces these; '/' is additionally forbidden
        // here so an untrusted suggested name cannot select a filesystem path.
        // '|' is the usual page-title separator ("Title | Site"), so it maps
        // to '-' rather than '_' to keep the title's own punctuation.
        if (c == '|') out.push_back('-');
        else if (c < 32 || c == 127 || c == '<' || c == '>' || c == ':' ||
            c == '"' || c == '\\' || c == '?' || c == '*' || c == '/')
            out.push_back('_');
        else out.push_back(char(c));
    }
    out = clip(trim(out), 180);
    if (out == "." || out == "..") return "";
    return out;
}

struct Url {
    std::string text, host;
    unsigned port = 0;
    bool https = false;
};
inline bool parse_url(const std::string& raw, Url& out) {
    std::string s = trim(raw);
    size_t scheme_end = s.find("://");
    if (scheme_end == std::string::npos) return false;
    std::string scheme = lower(s.substr(0, scheme_end));
    if (scheme != "http" && scheme != "https") return false;
    size_t begin = scheme_end + 3, end = s.find_first_of("/?#", begin);
    if (end == std::string::npos) end = s.size();
    std::string authority = s.substr(begin, end - begin), host, port;
    if (authority.empty() || authority.find('@') != std::string::npos) return false;
    if (authority.front() == '[') {
        size_t close = authority.find(']');
        if (close == std::string::npos) return false;
        host = authority.substr(1, close - 1);
        if (close + 1 < authority.size()) {
            if (authority[close + 1] != ':') return false;
            port = authority.substr(close + 2);
        }
        if (host.find(':') == std::string::npos || host.find('%') != std::string::npos)
            return false;
    } else {
        size_t colon = authority.find(':');
        if (colon != std::string::npos) {
            host = authority.substr(0, colon);
            port = authority.substr(colon + 1);
        } else host = authority;
        if (host.find(':') != std::string::npos) return false;
    }
    if (host.empty() || host.front() == '.' || host.back() == '.') return false;
    for (unsigned char c : s)
        if (c <= 32 || c == 127 || c == '\\') return false;
    for (unsigned char c : host)
        if (!(c >= 'a' && c <= 'z') && !(c >= 'A' && c <= 'Z') &&
            !(c >= '0' && c <= '9') && c != '.' && c != '-' && c != ':')
            return false;
    unsigned p = scheme == "https" ? 443 : 80;
    if (authority.back() == ':' || (!port.empty() && port.size() > 5)) return false;
    if (!port.empty()) {
        p = 0;
        for (char c : port) {
            if (c < '0' || c > '9') return false;
            p = p * 10 + unsigned(c - '0');
        }
        if (!p || p > 65535) return false;
    }
    out = {s, lower(host), p, scheme == "https"};
    return true;
}
inline std::string http_url(const std::string& raw) {
    Url u;
    return parse_url(raw, u) ? u.text : "";
}

// ---- Signed-link hint -----------------------------------------------------
// A captured job keeps the pre-redirect URL as its durable URL; the signed
// final URL is a short-lived hint (URL + capture time only, never a cookie or
// credential). Provider-specific expiry parameters are deliberately not
// parsed: a conservative fixed TTL is used instead.
inline constexpr long long kSignedLinkHintTtlSeconds = 300; // easy to change
inline std::string signed_hint_key(long long id) {
    return "capture_final_url_" + std::to_string(id);
}
inline std::string signed_hint_time_key(long long id) {
    return "capture_final_url_time_" + std::to_string(id);
}
// Origin-leg evidence bound to the durable URL (never the signed hint).
inline std::string origin_headers_key(long long id) {
    return "capture_origin_headers_" + std::to_string(id);
}
inline std::string origin_cookies_key(long long id) {
    return "capture_origin_cookies_" + std::to_string(id);
}
// A hint is usable only when it was captured in the past and is within the
// TTL. Missing (0), future or stale timestamps are never fresh.
inline bool signed_hint_fresh(long long captured_at, long long now,
                              long long ttl = kSignedLinkHintTtlSeconds) {
    return captured_at > 0 && now >= captured_at && now - captured_at <= ttl;
}

inline bool safe_header(const std::string& name) {
    static const char* names[] = {
        "accept", "accept-language", "user-agent", "referer", "origin",
        "content-type", "content-disposition", "x-requested-with",
        "x-forwarded-for", "sec-fetch-site",
        "sec-fetch-mode", "sec-fetch-dest", "sec-ch-ua", "sec-ch-ua-mobile",
        "sec-ch-ua-platform", "upgrade-insecure-requests", "cache-control", "pragma"
    };
    std::string key = lower(trim(name));
    // Unlike Python, omit accept-encoding: WinHTTP cannot safely replay it
    // without decompressing before writing to disk.
    return std::find_if(std::begin(names), std::end(names),
                        [&](const char* n) { return key == n; }) != std::end(names);
}
inline std::map<std::string, std::string> safe_headers(const Json* source) {
    std::map<std::string, std::string> result;
    if (!source || source->type != Json::Type::object) return result;
    size_t budget = 0;
    for (const auto& [name, v] : source->fields) {
        if (!safe_header(name)) continue;
        std::string text;
        if (v.type == Json::Type::string || v.type == Json::Type::number ||
            v.type == Json::Type::boolean) text = v.text;
        else if (v.type == Json::Type::array) {
            for (const Json& item : v.items) {
                if (item.type != Json::Type::string) continue;
                if (!text.empty()) text += ", ";
                text += item.text;
                if (text.size() > 2048) break;
            }
        } else continue;
        text = clip(text, 2048);
        if (text.find_first_of("\r\n") != std::string::npos ||
            text.find('\0') != std::string::npos) continue;
        std::string key = lower(trim(name));
        if (budget + key.size() + text.size() + 4 > 16 * 1024) continue;
        budget += key.size() + text.size() + 4;
        result[key] = text;
    }
    return result;
}
inline std::string replay_headers(const std::map<std::string, std::string>& headers,
                                  const std::string& referer, const std::string& cookies) {
    std::string out;
    for (const auto& [key, text] : headers) {
        if (!safe_header(key) || text.size() > 2048 ||
            text.find_first_of("\r\n\0", 0, 3) != std::string::npos) continue;
        std::string display = key;
        bool start_word = true;
        for (char& ch : display) {
            if (start_word && ch >= 'a' && ch <= 'z')
                ch = char(ch - ('a' - 'A'));
            start_word = ch == '-';
        }
        std::string line = display + ": " + text + "\r\n";
        if (out.size() + line.size() <= 16 * 1024) out += line;
    }
    if (!http_url(referer).empty() && !headers.count("referer") &&
        out.size() + referer.size() + 11 <= 16 * 1024)
        out += "Referer: " + referer + "\r\n";
    if (!cookies.empty() && cookies.size() <= 8192 &&
        cookies.find_first_of("\r\n\0", 0, 3) == std::string::npos &&
        out.size() + cookies.size() + 10 <= 24 * 1024)
        out += "Cookie: " + cookies + "\r\n";
    return out;
}
inline bool numeric(const Json* j, long long& output) {
    if (!j || (j->type != Json::Type::number && j->type != Json::Type::string))
        return false;
    char* end = nullptr;
    double v = std::strtod(j->text.c_str(), &end);
    if (end == j->text.c_str() || *end || !std::isfinite(v)) return false;
    v = std::max(0.0, std::min(1e15, v));
    output = static_cast<long long>(v);
    return true;
}
struct Capture {
    std::string capture_id, method, url, original_url, source_url, referer;
    // `final_url` is only a hint (the short-lived signed target). `url` is the
    // durable pre-redirect URL a job must keep so Resume/Refresh re-resolves it.
    std::string final_url;
    std::string tab_url, tab_title, filename, mime_type, resource_type;
    std::string cookies, manifest_body;
    // Origin-leg evidence (durable URL), separate from the final-leg values.
    std::string origin_cookies;
    long long file_size = 0, status = 0;
    bool has_file_size = false, has_status = false, observed = false, manual = false;
    std::map<std::string, std::string> request_headers, response_headers;
    std::map<std::string, std::string> origin_request_headers;
};
// Sniff a manifest body by its prefix, independent of URL extension or MIME:
// HLS starts with #EXTM3U; DASH is an XML document whose root is <MPD (an
// optional XML declaration and leading whitespace/BOM are skipped).
enum class ManifestBodyKind { none, hls, dash };
inline ManifestBodyKind manifest_body_kind(const std::string& body) {
    size_t start = body.find_first_not_of(" \t\r\n\xEF\xBB\xBF");
    if (start == std::string::npos) return ManifestBodyKind::none;
    if (body.compare(start, 7, "#EXTM3U") == 0) return ManifestBodyKind::hls;
    if (body.compare(start, 5, "<?xml") == 0) {
        size_t close = body.find("?>", start);
        if (close == std::string::npos) return ManifestBodyKind::none;
        start = body.find_first_not_of(" \t\r\n", close + 2);
        if (start == std::string::npos) return ManifestBodyKind::none;
    }
    if (body.compare(start, 4, "<MPD") == 0) return ManifestBodyKind::dash;
    return ManifestBodyKind::none;
}
inline bool truthy(const Json* j) {
    if (!j || j->type == Json::Type::null) return false;
    if (j->type == Json::Type::boolean) return j->text == "true";
    if (j->type == Json::Type::string || j->type == Json::Type::number)
        return !j->text.empty() && j->text != "0";
    return true;
}
inline bool normalize_capture(const Json& message, Capture& out, std::string& error) {
    error.clear();
    if (message.type != Json::Type::object) { error = "invalid capture payload"; return false; }
    const Json* nested = message.get("data");
    const Json& source = nested && nested->type == Json::Type::object ? *nested : message;
    Capture c;
    // Pre-redirect URL first: a signed/final target expires, so it must never
    // become the persisted job URL. Keep it only as a hint in `final_url`.
    c.original_url = http_url(first(source, "originalUrl", "original_url"));
    c.url = c.original_url.empty() ? http_url(first(source, "url", "finalUrl"))
                                   : c.original_url;
    if (c.url.empty()) { error = "invalid url"; return false; }
    c.final_url = http_url(first(source, "finalUrl", "url"));
    c.capture_id = clip(first(source, "captureId", "capture_id"), 128);
    if (c.capture_id.find_first_of("\r\n\0", 0, 3) != std::string::npos) {
        error = "invalid capture id"; return false;
    }
    c.method = lower(value(source, "method"));
    if (c.method == "head") c.method = "HEAD";
    else if (c.method == "post") c.method = "POST";
    else c.method = "GET"; // live normalize_capture falls back to GET
    c.tab_url = http_url(first(source, "tabUrl", "page_url"));
    c.source_url = http_url(first(source, "sourceUrl", "source_url"));
    if (c.source_url.empty()) c.source_url = c.original_url;
    c.referer = http_url(value(source, "referer"));
    if (c.referer.empty()) c.referer = c.tab_url;
    c.tab_title = clip(first(source, "tabTitle", "tab_title"), 300);
    c.filename = filename(value(source, "filename"));
    c.mime_type = clip(first(source, "mimeType", "mime"), 120);
    c.resource_type = clip(value(source, "resourceType"), 40);
    c.has_file_size = numeric(source.get("fileSize"), c.file_size);
    if (!c.has_file_size) c.has_file_size = numeric(source.get("file_size"), c.file_size);
    c.has_status = numeric(source.get("status"), c.status);
    const Json* req = source.get("requestHeaders");
    if (!req || req->type != Json::Type::object || req->fields.empty()) req = source.get("headers");
    c.request_headers = safe_headers(req);
    c.response_headers = safe_headers(source.get("responseHeaders"));
    c.cookies = clip(value(source, "cookies"), 8192);
    if (c.cookies.find_first_of("\r\n\0", 0, 3) != std::string::npos)
        c.cookies.clear(); // never replay header injection through dedicated cookie field
    // Origin-leg evidence uses the same allowlist and injection checks.
    c.origin_request_headers = safe_headers(source.get("originRequestHeaders"));
    c.origin_cookies = clip(value(source, "originCookies"), 8192);
    if (c.origin_cookies.find_first_of("\r\n\0", 0, 3) != std::string::npos)
        c.origin_cookies.clear();
    c.observed = truthy(source.get("observed"));
    c.manual = truthy(source.get("manual"));
    c.manifest_body = clip(value(source, "manifestBody"), 262144);
    if (manifest_body_kind(c.manifest_body) == ManifestBodyKind::none)
        c.manifest_body.clear();
    out = std::move(c);
    return true;
}

// A pure DNS-result policy. The caller must resolve *every* address, reject
// empty/failed resolution, check each redirect target, and connect to a
// validated/pinned address (not re-resolve after the check). Never use a
// private-host override in the installed extension or production host.
inline bool public_ipv4(const std::string& address) {
    unsigned v[4] = {};
    size_t pos = 0;
    for (int i = 0; i < 4; ++i) {
        size_t end = address.find('.', pos);
        if ((end == std::string::npos) != (i == 3)) return false;
        std::string part = address.substr(pos, end == std::string::npos ? end : end - pos);
        if (part.empty() || part.size() > 3 || (part.size() > 1 && part[0] == '0'))
            return false;
        unsigned n = 0;
        for (char ch : part) {
            if (ch < '0' || ch > '9') return false;
            n = n * 10 + unsigned(ch - '0');
        }
        if (n > 255) return false;
        v[i] = n;
        pos = end + 1;
    }
    unsigned a = v[0], b = v[1], d = v[2];
    return a >= 1 && a <= 223 && a != 10 && a != 127 &&
           !(a == 100 && b >= 64 && b <= 127) &&
           !(a == 169 && b == 254) && !(a == 172 && b >= 16 && b <= 31) &&
           !(a == 192 && (b == 168 || b == 0 || (b == 88 && d == 99))) &&
           !(a == 198 && (b == 18 || b == 19)) &&
           !(a == 198 && b == 51 && d == 100) &&
           !(a == 203 && b == 0 && d == 113) &&
           !(a == 192 && b == 0 && d == 2);
}
inline bool public_ipv6(const std::string& raw) {
    // Conservative global-unicast check. Exclude mapped/translated IPv4,
    // documentation and special-purpose blocks; reject ambiguous literals.
    std::string s = lower(raw);
    if (s.find('.') != std::string::npos || s.find('%') != std::string::npos ||
        s.find(":::") != std::string::npos) return false;
    size_t double_colon = s.find("::");
    if (double_colon != std::string::npos && s.find("::", double_colon + 2) != std::string::npos)
        return false;
    std::vector<unsigned> chunks;
    size_t pos = 0;
    while (pos < s.size()) {
        size_t end = s.find(':', pos);
        if (end == pos) { pos = end + 1; continue; }
        std::string part = s.substr(pos, end == std::string::npos ? end : end - pos);
        if (part.size() > 4 || part.empty()) return false;
        unsigned n = 0;
        for (char c : part) {
            unsigned digit = c >= '0' && c <= '9' ? unsigned(c - '0') :
                c >= 'a' && c <= 'f' ? unsigned(c - 'a' + 10) : 16;
            if (digit == 16) return false;
            n = n * 16 + digit;
        }
        chunks.push_back(n);
        pos = end == std::string::npos ? s.size() : end + 1;
    }
    if ((double_colon == std::string::npos && chunks.size() != 8) ||
        (double_colon != std::string::npos && chunks.size() >= 8) || chunks.empty())
        return false;
    // The first hextet precedes any "::" in globally routable 2000::/3.
    unsigned top = chunks.front();
    return top >= 0x2000 && top <= 0x3fff &&
           !(top == 0x2001 && chunks.size() >= 2 &&
             (chunks[1] == 0x0db8 || chunks[1] == 0)) &&
           !(top == 0x2002); // 6to4 can tunnel to private IPv4
}
inline bool public_address(const std::string& address) {
    return address.find(':') == std::string::npos ?
        public_ipv4(address) : public_ipv6(address);
}
// Canonical dotted-quad syntax only: four decimal octets, no leading zeroes
// (other than a bare "0"), each <= 255. Range policy lives in public_ipv4.
inline bool canonical_ipv4(const std::string& raw) {
    std::string s = trim(raw);
    size_t pos = 0;
    for (int i = 0; i < 4; ++i) {
        size_t end = s.find('.', pos);
        if ((end == std::string::npos) != (i == 3)) return false;
        std::string part = s.substr(pos, end == std::string::npos ? end : end - pos);
        if (part.empty() || part.size() > 3 || (part.size() > 1 && part[0] == '0'))
            return false;
        unsigned n = 0;
        for (char ch : part) {
            if (ch < '0' || ch > '9') return false;
            n = n * 10 + unsigned(ch - '0');
        }
        if (n > 255) return false;
        pos = end == std::string::npos ? end : end + 1;
    }
    return true;
}
// Parse an IPv6 literal (no zone id, no embedded IPv4) into eight 16-bit
// words so two different spellings of the same address ("2606:4700::1111"
// vs the resolver's expanded form) compare equal. Pure text parsing: this
// header stays independent of Winsock.
inline bool ipv6_words(const std::string& raw, std::vector<unsigned>& out) {
    std::string s = lower(trim(raw));
    if (s.empty() || s.find('.') != std::string::npos ||
        s.find('%') != std::string::npos)
        return false;
    size_t double_colon = s.find("::");
    if (double_colon != std::string::npos &&
        s.find("::", double_colon + 2) != std::string::npos)
        return false;
    auto parse_part = [](const std::string& part, std::vector<unsigned>& into) {
        if (part.empty()) return false;
        size_t pos = 0;
        while (pos <= part.size()) {
            size_t end = part.find(':', pos);
            std::string chunk = part.substr(
                pos, end == std::string::npos ? end : end - pos);
            if (chunk.empty() || chunk.size() > 4) return false;
            unsigned n = 0;
            for (char c : chunk) {
                unsigned digit = c >= '0' && c <= '9' ? unsigned(c - '0') :
                    c >= 'a' && c <= 'f' ? unsigned(c - 'a' + 10) : 16;
                if (digit == 16) return false;
                n = n * 16 + digit;
            }
            into.push_back(n);
            if (end == std::string::npos) break;
            pos = end + 1;
        }
        return true;
    };
    std::vector<unsigned> head, tail;
    if (double_colon == std::string::npos) {
        if (!parse_part(s, head) || head.size() != 8) return false;
        out = std::move(head);
        return true;
    }
    std::string before = s.substr(0, double_colon);
    std::string after = s.substr(double_colon + 2);
    if (!before.empty() && !parse_part(before, head)) return false;
    if (!after.empty() && !parse_part(after, tail)) return false;
    if (head.size() + tail.size() >= 8) return false;
    out = head;
    out.insert(out.end(), 8 - head.size() - tail.size(), 0);
    out.insert(out.end(), tail.begin(), tail.end());
    return true;
}
// Binary-equivalent comparison for numeric literals: IPv6 spellings are
// normalized through ipv6_words, IPv4 stays textual (canonical dotted quad).
inline bool same_numeric_address(const std::string& a, const std::string& b) {
    bool a6 = trim(a).find(':') != std::string::npos;
    bool b6 = trim(b).find(':') != std::string::npos;
    if (a6 != b6) return false;
    if (!a6) return lower(trim(a)) == lower(trim(b));
    std::vector<unsigned> wa, wb;
    return ipv6_words(a, wa) && ipv6_words(b, wb) && wa == wb;
}
inline bool is_localhost_name(const std::string& raw) {
    std::string h = lower(trim(raw));
    if (h == "localhost" || h == "localhost.localdomain") return true;
    auto ends_with = [&](const char* suffix) {
        std::string suf(suffix);
        return h.size() > suf.size() &&
               h.compare(h.size() - suf.size(), std::string::npos, suf) == 0;
    };
    return ends_with(".localhost") || ends_with(".localhost.localdomain");
}
// True when every label is decimal or 0x-hex: 127.1, 2130706433, 0x7f000001,
// 0177.0.0.1 and 0x7f.0.0.1 all qualify, a normal name such as
// "123.example.com" does not. Resolvers may reinterpret the first group as
// an IPv4 literal, so callers must not hand those spellings to WinHTTP.
inline bool looks_like_numeric_host(const std::string& raw) {
    std::string h = lower(trim(raw));
    if (h.empty() || h.find(':') != std::string::npos) return false;
    size_t pos = 0;
    while (pos <= h.size()) {
        size_t end = h.find('.', pos);
        std::string label = h.substr(pos, end == std::string::npos ? end : end - pos);
        if (label.empty()) return false;
        if (label.rfind("0x", 0) == 0) {
            if (label.size() <= 2) return false;
            for (size_t i = 2; i < label.size(); ++i) {
                char c = label[i];
                if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
            }
        } else {
            for (char c : label)
                if (c < '0' || c > '9') return false;
        }
        if (end == std::string::npos) break;
        pos = end + 1;
    }
    return true;
}
inline bool is_alternate_numeric_host(const std::string& raw) {
    std::string h = lower(trim(raw));
    // A canonical (possibly private) dotted quad is not an *alternate*
    // spelling; it is rejected separately as a non-public literal.
    return looks_like_numeric_host(h) && !canonical_ipv4(h);
}
inline bool is_blocked_host_name(const std::string& raw) {
    std::string h = lower(trim(raw));
    if (h.empty() || is_localhost_name(h)) return true;
    auto ends_with = [&](const char* suffix) {
        std::string suf(suffix);
        return h.size() > suf.size() &&
               h.compare(h.size() - suf.size(), std::string::npos, suf) == 0;
    };
    // mDNS / LAN search-domain suffixes are never public probe targets.
    return ends_with(".local") || ends_with(".localdomain");
}
inline bool public_probe_target(const std::string& url,
                                const std::vector<std::string>& resolved) {
    Url parsed;
    if (!parse_url(url, parsed) || resolved.empty() ||
        is_blocked_host_name(parsed.host))
        return false;
    if (parsed.host.find(':') != std::string::npos) {
        if (!public_ipv6(parsed.host)) return false;
    } else if (looks_like_numeric_host(parsed.host)) {
        // Reject canonical-private and alternate numeric spellings alike
        // (127.0.0.1, 127.1, decimal integer, octal/hex) before WinHTTP can
        // reinterpret them; only a canonical public quad passes here.
        if (!public_ipv4(parsed.host)) return false;
    }
    for (const std::string& address : resolved)
        if (!public_address(address)) return false;
    // The supplied DNS results must correspond to parsed.host; the caller
    // must verify this by resolving it, and pin the connection to that result.
    return true;
}
// ---- Pure network policy for later WinHTTP integration --------------------
// Everything below is deterministic decision logic over caller-supplied URL
// strings and DNS result strings. This header does not open sockets, resolve
// names, pin a connection, or set any WinHTTP option; the caller must
// resolve, validate with these helpers, and only then connect to the
// validated addresses while preserving the endpoint host for Host/TLS (see
// endpoint_server_name/endpoint_authority). Re-resolving a hostname after
// validation, or letting WinHTTP follow redirects itself, would void the
// checks here (TOCTOU / unchecked-hop bypass).
inline constexpr size_t kMaxRedirectHops = 10;
enum class NetworkReject {
    none,
    invalid_url,
    userinfo,
    non_http_scheme,
    https_downgrade,
    too_many_redirects,
    blocked_host,
    alternate_numeric_host,
    empty_dns,
    invalid_dns_address,
    non_public_dns,
    mixed_dns,
    dns_address_mismatch,
    invalid_redirect_status,
    missing_location,
    proxy_resolution_inapplicable
};
inline const char* network_reject_name(NetworkReject reason) {
    switch (reason) {
        case NetworkReject::none: return "none";
        case NetworkReject::invalid_url: return "invalid_url";
        case NetworkReject::userinfo: return "userinfo";
        case NetworkReject::non_http_scheme: return "non_http_scheme";
        case NetworkReject::https_downgrade: return "https_downgrade";
        case NetworkReject::too_many_redirects: return "too_many_redirects";
        case NetworkReject::blocked_host: return "blocked_host";
        case NetworkReject::alternate_numeric_host: return "alternate_numeric_host";
        case NetworkReject::empty_dns: return "empty_dns";
        case NetworkReject::invalid_dns_address: return "invalid_dns_address";
        case NetworkReject::non_public_dns: return "non_public_dns";
        case NetworkReject::mixed_dns: return "mixed_dns";
        case NetworkReject::dns_address_mismatch: return "dns_address_mismatch";
        case NetworkReject::invalid_redirect_status:
            return "invalid_redirect_status";
        case NetworkReject::missing_location: return "missing_location";
        case NetworkReject::proxy_resolution_inapplicable:
            return "proxy_resolution_inapplicable";
    }
    return "invalid_url";
}
struct DnsValidation {
    bool ok = false;
    NetworkReject reason = NetworkReject::empty_dns;
    // Lower-cased, de-duplicated, sorted; populated only when ok.
    std::vector<std::string> addresses;
};
// Every supplied address must be a public literal. One private address in a
// mixed answer rejects the whole set (a resolver must not be free to pick
// the unvalidated member), as do empty answers and non-address strings.
inline DnsValidation validate_public_addresses(
        const std::vector<std::string>& resolved) {
    DnsValidation out;
    if (resolved.empty()) { out.reason = NetworkReject::empty_dns; return out; }
    bool any_public = false, any_non_public = false, any_invalid = false;
    std::vector<std::string> normalized;
    for (const std::string& raw : resolved) {
        std::string address = lower(trim(raw));
        if (address.empty()) { any_invalid = true; continue; }
        normalized.push_back(address);
        if (public_address(address)) any_public = true;
        else if (address.find(':') != std::string::npos) any_non_public = true;
        else if (canonical_ipv4(address)) any_non_public = true;
        else any_invalid = true;
    }
    if (any_invalid) { out.reason = NetworkReject::invalid_dns_address; return out; }
    if (any_public && any_non_public) { out.reason = NetworkReject::mixed_dns; return out; }
    if (any_non_public || !any_public) {
        out.reason = NetworkReject::non_public_dns;
        return out;
    }
    std::sort(normalized.begin(), normalized.end());
    normalized.erase(std::unique(normalized.begin(), normalized.end()),
                     normalized.end());
    out.ok = true;
    out.reason = NetworkReject::none;
    out.addresses = std::move(normalized);
    return out;
}
inline NetworkReject target_scheme_reject(const std::string& raw) {
    std::string s = trim(raw);
    if (s.empty()) return NetworkReject::invalid_url;
    size_t scheme_end = s.find("://");
    if (scheme_end == std::string::npos) {
        // "ftp:host", "file:///..." style input without "//" after an
        // http(s) scheme is malformed rather than a new scheme.
        size_t colon = s.find(':');
        size_t boundary = s.find_first_of("/?#");
        if (colon != std::string::npos &&
            (boundary == std::string::npos || colon < boundary) && colon > 0) {
            std::string scheme = lower(s.substr(0, colon));
            bool token = scheme.front() >= 'a' && scheme.front() <= 'z';
            for (char c : scheme)
                token = token && ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                                  c == '+' || c == '-' || c == '.');
            if (token && scheme != "http" && scheme != "https")
                return NetworkReject::non_http_scheme;
        }
        return NetworkReject::invalid_url;
    }
    std::string scheme = lower(s.substr(0, scheme_end));
    if (scheme != "http" && scheme != "https")
        return NetworkReject::non_http_scheme;
    size_t begin = scheme_end + 3;
    size_t end = s.find_first_of("/?#", begin);
    if (end == std::string::npos) end = s.size();
    if (s.substr(begin, end - begin).find('@') != std::string::npos)
        return NetworkReject::userinfo;
    return NetworkReject::none;
}
// Strict public-target check shared by the first hop and every redirect hop.
// `resolved` must be the complete DNS answer for the URL host (from the
// caller's own lookup); for an IP-literal host it must contain that literal,
// otherwise another address could be substituted (dns_address_mismatch).
inline NetworkReject validate_public_target(const std::string& url,
                                            const std::vector<std::string>& resolved,
                                            Url* parsed_out = nullptr) {
    NetworkReject scheme = target_scheme_reject(url);
    if (scheme != NetworkReject::none) return scheme;
    Url parsed;
    if (!parse_url(url, parsed)) return NetworkReject::invalid_url;
    if (is_alternate_numeric_host(parsed.host))
        return NetworkReject::alternate_numeric_host;
    if (is_blocked_host_name(parsed.host)) return NetworkReject::blocked_host;
    bool literal = false;
    if (parsed.host.find(':') != std::string::npos) {
        literal = true;
        if (!public_ipv6(parsed.host)) return NetworkReject::non_public_dns;
    } else if (looks_like_numeric_host(parsed.host)) {
        literal = true;
        if (!public_ipv4(parsed.host)) return NetworkReject::non_public_dns;
    }
    DnsValidation dns = validate_public_addresses(resolved);
    if (!dns.ok) return dns.reason;
    if (literal && std::find_if(dns.addresses.begin(), dns.addresses.end(),
                                [&](const std::string& address) {
                                    return same_numeric_address(address,
                                                                parsed.host);
                                }) == dns.addresses.end())
        return NetworkReject::dns_address_mismatch;
    if (parsed_out) *parsed_out = parsed;
    return NetworkReject::none;
}
inline bool is_public_target(const std::string& url,
                             const std::vector<std::string>& resolved) {
    return validate_public_target(url, resolved) == NetworkReject::none;
}
// A validated scheme/host/port plus the exact address set approved for it.
// The binding string is the deterministic value a pinner must reproduce
// immediately before connecting; it is a comparison aid, not a socket.
struct ResolvedEndpoint {
    std::string scheme, host;
    unsigned port = 0;
    bool https = false;
    std::vector<std::string> addresses;
    bool valid() const {
        if ((scheme != "http" && scheme != "https") || host.empty() || !port ||
            addresses.empty())
            return false;
        if ((scheme == "https") != https) return false;
        if (is_alternate_numeric_host(host) || is_blocked_host_name(host))
            return false;
        bool literal = false;
        if (host.find(':') != std::string::npos) {
            literal = true;
            if (!public_ipv6(host)) return false;
        } else if (looks_like_numeric_host(host)) {
            literal = true;
            if (!public_ipv4(host)) return false;
        }
        DnsValidation dns = validate_public_addresses(addresses);
        if (!dns.ok) return false;
        return !literal ||
               std::find_if(dns.addresses.begin(), dns.addresses.end(),
                            [&](const std::string& address) {
                                return same_numeric_address(address, host);
                            }) != dns.addresses.end();
    }
};
inline bool make_resolved_endpoint(const std::string& url,
                                   const std::vector<std::string>& resolved,
                                   ResolvedEndpoint& out,
                                   NetworkReject* reason = nullptr) {
    Url parsed;
    NetworkReject verdict = validate_public_target(url, resolved, &parsed);
    if (reason) *reason = verdict;
    if (verdict != NetworkReject::none) { out = ResolvedEndpoint{}; return false; }
    DnsValidation dns = validate_public_addresses(resolved);
    out = ResolvedEndpoint{
        parsed.https ? "https" : "http", parsed.host, parsed.port, parsed.https,
        dns.addresses};
    return out.valid();
}
inline std::string endpoint_binding(const ResolvedEndpoint& endpoint) {
    if (!endpoint.valid()) return "";
    std::vector<std::string> addresses;
    for (const std::string& a : endpoint.addresses) addresses.push_back(lower(trim(a)));
    std::sort(addresses.begin(), addresses.end());
    addresses.erase(std::unique(addresses.begin(), addresses.end()), addresses.end());
    std::string host = endpoint.host.find(':') == std::string::npos
        ? endpoint.host : "[" + endpoint.host + "]";
    std::string out = endpoint.scheme + "://" + host + ":" +
                      std::to_string(endpoint.port) + "|";
    for (size_t i = 0; i < addresses.size(); ++i) {
        if (i) out += ",";
        out += addresses[i];
    }
    return out;
}
inline std::string endpoint_binding(const std::string& url,
                                    const std::vector<std::string>& resolved) {
    ResolvedEndpoint endpoint;
    return make_resolved_endpoint(url, resolved, endpoint)
        ? endpoint_binding(endpoint) : "";
}
inline bool endpoint_matches(const ResolvedEndpoint& endpoint,
                             const std::string& url,
                             const std::vector<std::string>& resolved) {
    std::string expected = endpoint_binding(url, resolved);
    return !expected.empty() && expected == endpoint_binding(endpoint);
}
// Authority/Host to present while connecting to a pinned address, and the
// server name to verify TLS against. Neither performs the connection.
inline std::string endpoint_authority(const ResolvedEndpoint& endpoint) {
    if (!endpoint.valid()) return "";
    std::string host = endpoint.host.find(':') == std::string::npos
        ? endpoint.host : "[" + endpoint.host + "]";
    return host + ":" + std::to_string(endpoint.port);
}
inline std::string endpoint_server_name(const ResolvedEndpoint& endpoint) {
    return endpoint.valid() ? endpoint.host : "";
}
struct RedirectDecision {
    bool allowed = false;
    NetworkReject reason = NetworkReject::invalid_url;
};
// One hop. `hops_followed` counts redirects already taken, so a chain may
// contain at most `max_hops` targets. The target must be absolute: the
// caller resolves a relative Location against the current URL first, then
// validates the result exactly like this. An https -> http hop is a
// downgrade and is rejected even if the target itself is public.
inline RedirectDecision validate_redirect_target(
        const std::string& current_url, const std::string& target_url,
        const std::vector<std::string>& target_resolved,
        size_t hops_followed = 0, size_t max_hops = kMaxRedirectHops) {
    if (hops_followed >= max_hops)
        return {false, NetworkReject::too_many_redirects};
    NetworkReject verdict = validate_public_target(target_url, target_resolved);
    if (verdict != NetworkReject::none) return {false, verdict};
    Url current, target;
    if (!parse_url(current_url, current) || !parse_url(target_url, target))
        return {false, NetworkReject::invalid_url};
    if (current.https && !target.https)
        return {false, NetworkReject::https_downgrade};
    return {true, NetworkReject::none};
}
struct RedirectHop {
    std::string url;
    std::vector<std::string> resolved;
};
// Sequential chain check: the initial URL and every hop, in order, with the
// downgrade rule applied between consecutive URLs. Stops at the first
// rejection; the caller validates hop-by-hop as responses arrive rather
// than only after the whole chain is known.
inline RedirectDecision validate_redirect_chain(
        const std::string& initial_url,
        const std::vector<std::string>& initial_resolved,
        const std::vector<RedirectHop>& hops,
        size_t max_hops = kMaxRedirectHops) {
    NetworkReject verdict = validate_public_target(initial_url, initial_resolved);
    if (verdict != NetworkReject::none) return {false, verdict};
    std::string current = initial_url;
    for (size_t i = 0; i < hops.size(); ++i) {
        RedirectDecision step = validate_redirect_target(
            current, hops[i].url, hops[i].resolved, i, max_hops);
        if (!step.allowed) return step;
        current = hops[i].url;
    }
    return {true, NetworkReject::none};
}
inline bool same_origin(const std::string& a, const std::string& b) {
    Url ua, ub;
    return parse_url(a, ua) && parse_url(b, ub) && ua.https == ub.https &&
           ua.host == ub.host && ua.port == ub.port;
}

// ---- Cross-origin replay filter (download redirect hops) -------------------
// A captured download can hop from the page host to a signed CDN host. The
// whole captured header list must NOT be dropped there: a browser-neutral
// Accept/User-Agent/Sec-Fetch set and a reduced Referer are exactly what a
// hotlink-protected CDN needs. Credentials and session-bearing fields never
// cross an origin. This is pure policy -- no sockets, no DNS, no WinHTTP.
namespace cross_origin_detail {
inline std::string narrow_ascii(const std::wstring& s) {
    std::string out;
    out.reserve(s.size());
    for (wchar_t c : s) out.push_back(c >= 0 && c <= 0x7f ? char(c) : '?');
    return out;
}
inline std::wstring wide_ascii(const std::string& s) {
    return std::wstring(s.begin(), s.end());
}
inline std::string origin_only(const std::string& url) {
    Url u;
    if (!parse_url(url, u)) return "";
    std::string out = std::string(u.https ? "https://" : "http://") + u.host;
    if (u.port != (u.https ? 443u : 80u)) out += ":" + std::to_string(u.port);
    out += "/";
    return out;
}
inline bool replayable_across_origin(const std::string& key) {
    // Credentials / session state and proxy auth never leave their origin.
    if (key.find("auth") != std::string::npos ||
        key.find("token") != std::string::npos ||
        key.find("session") != std::string::npos ||
        key.find("csrf") != std::string::npos ||
        key.find("cookie") != std::string::npos ||
        key.find("proxy-") != std::string::npos)
        return false;
    // Framing, transport-generated and captured range fields (existing rules).
    if (key == "range" || key == "if-range" || key == "host" ||
        key == "content-length" || key == "transfer-encoding" ||
        key == "connection" || key == "proxy-authorization" ||
        key == "expect" || key == "te" || key == "trailer" ||
        key == "keep-alive" || key == "upgrade" ||
        key == "accept-encoding")
        return false;
    // Allow-list: browser-neutral fields the target may legitimately inspect.
    return key == "user-agent" || key == "accept" || key == "accept-language" ||
           key == "origin" || key == "upgrade-insecure-requests" ||
           key.compare(0, 10, "sec-fetch-") == 0;
}
} // namespace cross_origin_detail

// `original_page_origin` is the originally captured Referer (a full URL or an
// already-reduced origin). Its ORIGIN ONLY is emitted as the new Referer, and
// only when a Referer was captured at all -- never the full path/query, never
// invented from the page URL when no Referer was present.
inline std::vector<std::pair<std::string, std::string>>
filter_headers_for_cross_origin_hop(
        const std::vector<std::pair<std::string, std::string>>& headers,
        const std::string& original_page_origin) {
    const std::string referer_origin =
        cross_origin_detail::origin_only(original_page_origin);
    bool had_referer = false;
    std::vector<std::pair<std::string, std::string>> out;
    for (const auto& [name, text] : headers) {
        const std::string key = lower(trim(name));
        if (key == "referer") { had_referer = true; continue; }
        if (!cross_origin_detail::replayable_across_origin(key)) continue;
        if (text.find_first_of("\r\n") != std::string::npos ||
            text.find('\0') != std::string::npos)
            continue;
        out.emplace_back(name, text);
    }
    if (had_referer && !referer_origin.empty())
        out.emplace_back("Referer", referer_origin);
    return out;
}

inline std::vector<std::pair<std::wstring, std::wstring>>
filter_headers_for_cross_origin_hop(
        const std::vector<std::pair<std::wstring, std::wstring>>& headers,
        const std::wstring& original_page_origin) {
    std::vector<std::pair<std::string, std::string>> narrow;
    narrow.reserve(headers.size());
    for (const auto& [name, value] : headers)
        narrow.emplace_back(cross_origin_detail::narrow_ascii(name),
                            cross_origin_detail::narrow_ascii(value));
    auto filtered = filter_headers_for_cross_origin_hop(
        narrow, cross_origin_detail::narrow_ascii(original_page_origin));
    std::vector<std::pair<std::wstring, std::wstring>> out;
    out.reserve(filtered.size());
    for (const auto& [name, value] : filtered)
        out.emplace_back(cross_origin_detail::wide_ascii(name),
                         cross_origin_detail::wide_ascii(value));
    return out;
}
// Captured headers are never inherited across origins, and credentials are
// never inherited at all: Authorization/Cookie (and proxy credentials) are
// absent from safe_headers by contract, and a hand-built map cannot smuggle
// them back through this filter. The dedicated Capture.cookies field is the
// only cookie source, and only same-origin (see may_forward_dedicated_cookies).
inline bool may_inherit_capture_header(const std::string& from_url,
                                       const std::string& to_url,
                                       const std::string& name) {
    std::string key = lower(trim(name));
    if (key == "authorization" || key == "cookie" ||
        key == "proxy-authorization" || key == "host" ||
        key == "content-length" || key == "transfer-encoding" ||
        key == "connection" || key == "range" || key == "if-range")
        return false;
    if (!same_origin(from_url, to_url)) return false;
    return safe_header(key);
}
inline bool may_forward_dedicated_cookies(const std::string& from_url,
                                          const std::string& to_url,
                                          const std::string& cookies) {
    // Mirrors replay_headers constraints for the dedicated field.
    return same_origin(from_url, to_url) && !cookies.empty() &&
           cookies.size() <= 8192 &&
           cookies.find_first_of("\r\n") == std::string::npos &&
           cookies.find('\0') == std::string::npos;
}
inline std::string redirect_referer(const std::string& from_url,
                                    const std::string& to_url) {
    if (!same_origin(from_url, to_url)) return "";
    std::string referer = trim(from_url);
    size_t fragment = referer.find('#');
    if (fragment != std::string::npos) referer.erase(fragment);
    return http_url(referer);
}
inline bool may_forward_referer(const std::string& from_url,
                                const std::string& to_url) {
    return !redirect_referer(from_url, to_url).empty();
}
struct RedirectHeaderPolicy {
    bool same_origin = false;
    bool inherit_safe_headers = false;
    bool forward_dedicated_cookies = false;
    bool forward_referer = false;
};
inline RedirectHeaderPolicy redirect_header_policy(
        const std::string& from_url, const std::string& to_url,
        const std::string& dedicated_cookies = "") {
    RedirectHeaderPolicy policy;
    policy.same_origin = same_origin(from_url, to_url);
    policy.inherit_safe_headers = policy.same_origin;
    policy.forward_dedicated_cookies =
        may_forward_dedicated_cookies(from_url, to_url, dedicated_cookies);
    policy.forward_referer = may_forward_referer(from_url, to_url);
    return policy;
}
// Filter a captured header map for the next hop. Same-origin keeps only
// safe_header entries that also pass may_inherit_capture_header; any
// cross-origin hop yields an empty map (the client may still add its own
// generic defaults, which is not inheritance of captured state).
inline std::map<std::string, std::string> headers_for_redirect(
        const std::map<std::string, std::string>& headers,
        const std::string& from_url, const std::string& to_url) {
    std::map<std::string, std::string> out;
    if (!same_origin(from_url, to_url)) return out;
    for (const auto& [name, text] : headers) {
        if (!may_inherit_capture_header(from_url, to_url, name)) continue;
        if (text.size() > 2048 ||
            text.find_first_of("\r\n") != std::string::npos ||
            text.find('\0') != std::string::npos) continue;
        out[lower(trim(name))] = text;
    }
    return out;
}
// ---- Redirect absolutization, hop-loop planning, proxy applicability -----
// Pure policy only: these helpers resolve a Location string against the
// current URL (RFC 3986 section 5.2, restricted to http/https), decide the
// method/body and header treatment for the next hop, and state whether a
// local DNS validation can honestly be claimed. They open no sockets,
// perform no DNS lookup, set no WinHTTP option, and do NOT pin a connection
// to a validated address; the caller in native/main.cpp must still resolve,
// validate, connect (see the WinHttpConnect caveat in the integration notes
// for this change), disable automatic redirects, and re-validate every hop.
inline std::string redirect_strip_fragment(const std::string& value) {
    size_t fragment = value.find('#');
    return fragment == std::string::npos ? value : value.substr(0, fragment);
}
inline bool redirect_forbidden_location_chars(const std::string& value) {
    for (unsigned char c : value)
        if (c <= 32 || c == 127 || c == '\\') return true;
    return false;
}
inline bool redirect_is_scheme_token(const std::string& scheme) {
    if (scheme.empty() || !(scheme.front() >= 'A' && scheme.front() <= 'Z') &&
        !(scheme.front() >= 'a' && scheme.front() <= 'z'))
        return false;
    for (char c : scheme) {
        bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                  (c >= '0' && c <= '9') || c == '+' || c == '-' || c == '.';
        if (!ok) return false;
    }
    return true;
}
inline std::string redirect_scheme_of(const std::string& url) {
    size_t colon = url.find("://");
    return colon == std::string::npos ? "" : lower(url.substr(0, colon));
}
inline std::string redirect_authority_of(const std::string& url) {
    size_t begin = url.find("://");
    if (begin == std::string::npos) return "";
    begin += 3;
    size_t end = url.find_first_of("/?#", begin);
    return url.substr(begin, end == std::string::npos ? end : end - begin);
}
inline std::string redirect_path_of(const std::string& url_without_fragment) {
    size_t begin = url_without_fragment.find("://");
    if (begin == std::string::npos) return "";
    begin = url_without_fragment.find('/', begin + 3);
    if (begin == std::string::npos) return "";
    size_t end = url_without_fragment.find('?', begin);
    return url_without_fragment.substr(
        begin, end == std::string::npos ? end : end - begin);
}
// RFC 3986 section 5.2.4 remove_dot_segments. Operates on the path only
// (query/fragment are split off by callers), so "." / ".." inside a query or
// a percent-encoded segment such as "%2e%2e" are data, not traversal here.
inline std::string remove_dot_segments(const std::string& path) {
    std::string input = path, output;
    auto drop_last_segment = [&]() {
        size_t slash = output.find_last_of('/');
        if (slash == std::string::npos) output.clear();
        else output.erase(slash);
    };
    while (!input.empty()) {
        if (input.compare(0, 3, "../") == 0) input.erase(0, 3);
        else if (input.compare(0, 2, "./") == 0) input.erase(0, 2);
        else if (input.compare(0, 3, "/./") == 0) input.replace(0, 3, "/");
        else if (input == "/.") input = "/";
        else if (input.compare(0, 4, "/../") == 0) {
            input.replace(0, 4, "/");
            drop_last_segment();
        } else if (input == "/..") {
            input = "/";
            drop_last_segment();
        } else if (input == "." || input == "..") input.clear();
        else {
            // Move the first segment (including a leading '/') to output.
            size_t begin = input[0] == '/' ? 1 : 0;
            size_t end = input.find('/', begin);
            if (end == std::string::npos) {
                output += input;
                input.clear();
            } else {
                output += input.substr(0, end);
                input.erase(0, end);
            }
        }
    }
    return output;
}
// Apply dot-segment removal to the path component of an absolute URL text
// (no fragment): "https://host/a/../b?x=1" -> "https://host/b?x=1".
inline std::string redirect_normalize_path(const std::string& url) {
    size_t scheme_end = url.find("://");
    if (scheme_end == std::string::npos) return url;
    size_t path_begin = url.find_first_of("/?", scheme_end + 3);
    if (path_begin == std::string::npos || url[path_begin] != '/') return url;
    size_t query = url.find('?', path_begin);
    std::string path = url.substr(
        path_begin, query == std::string::npos ? query : query - path_begin);
    std::string cleaned = remove_dot_segments(path);
    if (cleaned.empty()) cleaned = "/";
    return url.substr(0, path_begin) + cleaned +
           (query == std::string::npos ? "" : url.substr(query));
}
struct RedirectResolution {
    bool ok = false;
    NetworkReject reason = NetworkReject::invalid_url;
    std::string url; // absolutized, fragment-free, parse_url-valid when ok
    Url parsed;      // valid only when ok
};
// RFC 3986 section 5.2.2 restricted to http/https authority-form targets:
// absolute http(s) URL, network-path "//host/...", absolute-path "/x",
// relative path merged against the current path, query-only "?y", and
// fragment-only references. Fragments never survive into the result.
// Rejected (never repaired): empty Location (missing_location), any ASCII
// control/space or backslash anywhere in the raw Location, a non-http(s)
// scheme, "http:host" without "//", userinfo "@" in an authority, a colon
// in the first segment of an otherwise-relative reference, and empty
// authorities ("///x", "https:///x"). The result is a string to re-validate
// with validate_public_target/validate_redirect_target, not a connection.
inline RedirectResolution resolve_redirect_target(
        const std::string& current_url, const std::string& location) {
    RedirectResolution out;
    Url base;
    if (!parse_url(current_url, base)) {
        NetworkReject scheme = target_scheme_reject(current_url);
        out.reason = scheme != NetworkReject::none ? scheme
                                                   : NetworkReject::invalid_url;
        return out;
    }
    if (location.empty()) {
        out.reason = NetworkReject::missing_location;
        return out;
    }
    if (redirect_forbidden_location_chars(location)) {
        out.reason = NetworkReject::invalid_url;
        return out;
    }
    const std::string base_text = redirect_strip_fragment(trim(current_url));
    const std::string base_scheme = redirect_scheme_of(base_text);
    const std::string base_authority = redirect_authority_of(base_text);
    const std::string loc = redirect_strip_fragment(location);
    auto finish = [&](const std::string& candidate) {
        NetworkReject verdict = target_scheme_reject(candidate);
        if (verdict != NetworkReject::none) { out.reason = verdict; return out; }
        if (!parse_url(candidate, out.parsed)) {
            out.reason = NetworkReject::invalid_url;
            out.parsed = Url{};
            return out;
        }
        out.ok = true;
        out.reason = NetworkReject::none;
        out.url = candidate;
        return out;
    };
    if (loc.empty()) return finish(base_text); // fragment-only reference
    // A scheme is a valid token followed by ':' before any '/', '?' or '#'
    // (the fragment is already stripped). Anything else with such a colon
    // is an ambiguous first segment and is rejected, not treated as a path.
    size_t colon = loc.find(':');
    size_t first_delim = loc.find_first_of("/?");
    bool colon_in_first_segment =
        colon != std::string::npos && colon > 0 &&
        (first_delim == std::string::npos || colon < first_delim);
    if (colon_in_first_segment && redirect_is_scheme_token(loc.substr(0, colon))) {
        std::string scheme = lower(loc.substr(0, colon));
        if (scheme != "http" && scheme != "https") {
            out.reason = NetworkReject::non_http_scheme;
            return out;
        }
        if (loc.compare(colon, 3, "://") != 0) {
            out.reason = NetworkReject::invalid_url;
            return out;
        }
        return finish(redirect_normalize_path(loc));
    }
    if (colon_in_first_segment) {
        out.reason = NetworkReject::invalid_url;
        return out;
    }
    if (loc.compare(0, 2, "//") == 0) { // network-path reference
        std::string authority = redirect_authority_of(base_scheme + ":" + loc);
        if (authority.empty()) {
            out.reason = NetworkReject::invalid_url;
            return out;
        }
        if (authority.find('@') != std::string::npos) {
            out.reason = NetworkReject::userinfo;
            return out;
        }
        return finish(redirect_normalize_path(base_scheme + ":" + loc));
    }
    if (loc.front() == '/') { // absolute-path reference
        return finish(redirect_normalize_path(base_scheme + "://" +
                                              base_authority + loc));
    }
    if (loc.front() == '?') { // query-only: keep the current path verbatim
        std::string path = redirect_path_of(base_text);
        if (path.empty()) path = "/";
        return finish(base_scheme + "://" + base_authority + path + loc);
    }
    // Relative path: merge with the base path (RFC 3986 section 5.2.3),
    // then remove dot segments; the reference query (if any) replaces the
    // base query, and no base query is ever inherited by a path reference.
    size_t query = loc.find('?');
    std::string rel_path = loc.substr(0, query);
    std::string suffix = query == std::string::npos ? "" : loc.substr(query);
    std::string base_path = redirect_path_of(base_text);
    std::string merged;
    if (base_path.empty()) merged = "/" + rel_path;
    else {
        size_t slash = base_path.find_last_of('/');
        merged = (slash == std::string::npos ? rel_path
                                             : base_path.substr(0, slash + 1)) +
                 rel_path;
    }
    merged = remove_dot_segments(merged);
    if (merged.empty()) merged = "/";
    return finish(base_scheme + "://" + base_authority + merged + suffix);
}
inline bool resolve_redirect_target(const std::string& current_url,
                                    const std::string& location,
                                    std::string& out_url,
                                    NetworkReject* reason = nullptr) {
    RedirectResolution resolved = resolve_redirect_target(current_url, location);
    if (reason) *reason = resolved.reason;
    if (!resolved.ok) { out_url.clear(); return false; }
    out_url = resolved.url;
    return true;
}
// Method/body table (RFC 9110 section 15.4 plus long-standing browser
// practice for 301/302): GET and HEAD are preserved on every redirect
// status; POST becomes GET with the body dropped on 301/302/303; on 303
// every other method also becomes GET with the body dropped; 301/302 keep
// non-POST methods (and their bodies) as sent; 307/308 preserve method and
// body exactly, so the caller must be able to replay the body or stop.
// Any other status is not a followable redirect.
inline std::string normalized_redirect_method(const std::string& method) {
    std::string m = trim(method);
    for (char& c : m) if (c >= 'a' && c <= 'z') c = char(c - ('a' - 'A'));
    return m.empty() ? "GET" : m;
}
struct RedirectMethodDecision {
    bool valid_status = false;
    std::string next_method;
    bool drop_body = false;
    bool preserve_body = false;
};
inline RedirectMethodDecision redirect_method_decision(unsigned status,
                                                       const std::string& method) {
    RedirectMethodDecision out;
    std::string m = normalized_redirect_method(method);
    out.next_method = m;
    bool entity_bearing = m != "GET" && m != "HEAD";
    switch (status) {
        case 301:
        case 302:
            out.valid_status = true;
            if (m == "POST") { out.next_method = "GET"; out.drop_body = true; }
            else out.preserve_body = entity_bearing;
            return out;
        case 303:
            out.valid_status = true;
            if (entity_bearing) { out.next_method = "GET"; out.drop_body = true; }
            return out;
        case 307:
        case 308:
            out.valid_status = true;
            out.preserve_body = entity_bearing;
            return out;
        default:
            return out;
    }
}
inline std::string redirect_next_method(unsigned status,
                                        const std::string& method) {
    RedirectMethodDecision decision = redirect_method_decision(status, method);
    return decision.valid_status ? decision.next_method : "";
}
// Local DNS validation is only meaningful when the connection goes direct
// (no proxy, or the selected proxy is bypassed for this host): a proxy --
// HTTP, HTTPS CONNECT or SOCKS -- resolves the target name remotely, so a
// locally validated public answer says nothing about the address the proxy
// will connect to. `proxy_configured`/`proxy_bypassed`/`configuration_known`
// are caller-supplied facts about the session it will actually open (for
// example WinHTTP DEFAULT_PROXY results); if the caller cannot establish
// them, configuration_known must be false. For capture probe paths the
// decision fails closed: unknown or proxied transports stop the probe
// instead of letting it claim local validation.
enum class ProxyDnsApplicability {
    local_dns_applies,
    proxy_resolves_remotely,
    unknown_fail_closed
};
inline const char* proxy_dns_applicability_name(ProxyDnsApplicability value) {
    switch (value) {
        case ProxyDnsApplicability::local_dns_applies:
            return "local_dns_applies";
        case ProxyDnsApplicability::proxy_resolves_remotely:
            return "proxy_resolves_remotely";
        case ProxyDnsApplicability::unknown_fail_closed:
            return "unknown_fail_closed";
    }
    return "unknown_fail_closed";
}
struct ProxyDnsDecision {
    ProxyDnsApplicability applicability = ProxyDnsApplicability::unknown_fail_closed;
    bool local_dns_validation_applies = false;
    // True only for a capture probe path whose transport is not proven
    // direct/bypassed; such a probe must stop, not proceed unvalidated
    // while claiming the local checks in this header were applied.
    bool fail_closed_stop = true;
};
inline ProxyDnsDecision proxy_dns_decision(bool proxy_configured,
                                           bool proxy_bypassed,
                                           bool configuration_known,
                                           bool capture_probe_path = true) {
    ProxyDnsDecision out;
    out.fail_closed_stop = capture_probe_path;
    if (!configuration_known) {
        out.applicability = ProxyDnsApplicability::unknown_fail_closed;
        return out;
    }
    if (proxy_configured && !proxy_bypassed) {
        out.applicability = ProxyDnsApplicability::proxy_resolves_remotely;
        return out;
    }
    out.applicability = ProxyDnsApplicability::local_dns_applies;
    out.local_dns_validation_applies = true;
    out.fail_closed_stop = false;
    return out;
}
inline ProxyDnsDecision direct_proxy_dns_decision() {
    return proxy_dns_decision(false, false, true, true);
}
struct RedirectHopPlan {
    bool follow = false;
    NetworkReject reason = NetworkReject::invalid_url;
    std::string from_url;
    std::string target_url; // absolutized + validated when follow
    std::string next_method;
    bool drop_body = false;
    bool preserve_body = false;
    size_t hops_followed = 0; // count after this hop, when follow
    RedirectHeaderPolicy header_policy;
    // Captured headers permitted on the next hop (headers_for_redirect;
    // content-type/content-length additionally removed when drop_body).
    std::map<std::string, std::string> headers;
    std::string referer;               // redirect_referer(from, target)
    std::string forward_cookies;       // dedicated cookies iff policy allows
    ResolvedEndpoint target_endpoint;  // valid only when follow
};
// Stateful hop planner. Construction validates the initial URL exactly like
// a redirect target (validate_public_target with the caller-supplied,
// complete DNS answer for its host) and fails closed unless the caller
// supplies a ProxyDnsDecision proving direct/bypassed transport for a
// capture probe. plan_redirect() is pure: it absolutizes the Location,
// re-validates the target with validate_redirect_target (public DNS,
// downgrade and hop-budget rules), applies the method table, and computes
// the same-origin header policy. advance() commits a followed plan as the
// new current hop. Nothing here connects, resolves or pins anything.
struct HopLoop {
    bool valid = false;
    NetworkReject reason = NetworkReject::invalid_url;
    std::string current_url;
    std::string method = "GET";
    size_t hops_followed = 0;
    size_t max_hops = kMaxRedirectHops;
    std::map<std::string, std::string> headers;
    std::string dedicated_cookies;
    ProxyDnsDecision proxy;

    RedirectHopPlan plan_redirect(
            unsigned status, const std::string& location,
            const std::vector<std::string>& target_resolved) const {
        RedirectHopPlan plan;
        plan.from_url = current_url;
        plan.hops_followed = hops_followed;
        if (!valid) { plan.reason = reason; return plan; }
        if (proxy.fail_closed_stop) {
            plan.reason = NetworkReject::proxy_resolution_inapplicable;
            return plan;
        }
        RedirectMethodDecision method_decision =
            redirect_method_decision(status, method);
        if (!method_decision.valid_status) {
            plan.reason = NetworkReject::invalid_redirect_status;
            return plan;
        }
        RedirectResolution resolved = resolve_redirect_target(current_url, location);
        if (!resolved.ok) { plan.reason = resolved.reason; return plan; }
        RedirectDecision verdict = validate_redirect_target(
            current_url, resolved.url, target_resolved, hops_followed, max_hops);
        if (!verdict.allowed) { plan.reason = verdict.reason; return plan; }
        ResolvedEndpoint endpoint;
        if (!make_resolved_endpoint(resolved.url, target_resolved, endpoint)) {
            plan.reason = NetworkReject::invalid_url;
            return plan;
        }
        plan.follow = true;
        plan.reason = NetworkReject::none;
        plan.target_url = resolved.url;
        plan.next_method = method_decision.next_method;
        plan.drop_body = method_decision.drop_body;
        plan.preserve_body = method_decision.preserve_body;
        plan.hops_followed = hops_followed + 1;
        plan.header_policy = redirect_header_policy(
            current_url, resolved.url, dedicated_cookies);
        plan.headers = headers_for_redirect(headers, current_url, resolved.url);
        if (plan.drop_body) {
            plan.headers.erase("content-type");
            plan.headers.erase("content-length");
        }
        plan.referer = redirect_referer(current_url, resolved.url);
        if (plan.header_policy.forward_dedicated_cookies)
            plan.forward_cookies = dedicated_cookies;
        plan.target_endpoint = endpoint;
        return plan;
    }
    bool advance(const RedirectHopPlan& plan) {
        if (!plan.follow || plan.from_url != current_url ||
            plan.hops_followed != hops_followed + 1)
            return false;
        current_url = plan.target_url;
        method = plan.next_method;
        headers = plan.headers;
        dedicated_cookies = plan.forward_cookies;
        hops_followed = plan.hops_followed;
        return true;
    }
};
inline bool make_hop_loop(const std::string& initial_url,
                          const std::vector<std::string>& initial_resolved,
                          const std::string& method,
                          const std::map<std::string, std::string>& headers,
                          const std::string& dedicated_cookies,
                          const ProxyDnsDecision& proxy, HopLoop& out,
                          size_t max_hops = kMaxRedirectHops) {
    out = HopLoop{};
    out.proxy = proxy;
    out.max_hops = max_hops;
    out.method = normalized_redirect_method(method);
    NetworkReject verdict = validate_public_target(initial_url, initial_resolved);
    out.reason = verdict;
    if (verdict != NetworkReject::none) return false;
    if (proxy.fail_closed_stop) {
        out.reason = NetworkReject::proxy_resolution_inapplicable;
        return false;
    }
    Url parsed;
    if (!parse_url(initial_url, parsed)) {
        out.reason = NetworkReject::invalid_url;
        return false;
    }
    out.valid = true;
    out.reason = NetworkReject::none;
    out.current_url = redirect_strip_fragment(trim(initial_url));
    out.headers = headers;
    out.dedicated_cookies = dedicated_cookies;
    return true;
}
inline bool make_direct_hop_loop(
        const std::string& initial_url,
        const std::vector<std::string>& initial_resolved,
        const std::string& method,
        const std::map<std::string, std::string>& headers,
        const std::string& dedicated_cookies, HopLoop& out,
        size_t max_hops = kMaxRedirectHops) {
    // Explicitly asserts the caller will open a direct (no-proxy) session;
    // the DEFAULT_PROXY/unknown case must use make_hop_loop with
    // proxy_dns_decision(...) instead and will fail closed for probes.
    return make_hop_loop(initial_url, initial_resolved, method, headers,
                         dedicated_cookies, direct_proxy_dns_decision(), out,
                         max_hops);
}
inline RedirectHopPlan plan_redirect_hop(
        const HopLoop& loop, unsigned status, const std::string& location,
        const std::vector<std::string>& target_resolved) {
    return loop.plan_redirect(status, location, target_resolved);
}

// ---- Connect-plan logic (DNS pinning spike, Part A) --------------------
// Pure decision logic only: this opens no sockets, resolves no names and
// sets no WinHTTP option, exactly like the helpers above. A ConnectPlan
// records, for one already-resolved hop, which validated address a pinner
// must dial (connect_address, the first address in sorted binding order),
// which Host authority and TLS server name it must present, and --
// honestly -- whether that plan can genuinely be pinned with a transport
// whose connect target, SNI and certificate name all follow from the
// validated endpoint. WinHTTP derives SNI/cert name from the
// WinHttpConnect host, so for https-by-hostname there is no pinning
// through WinHttpConnect alone: such plans are marked
// custom_transport_required with pinned=false, never pinned=true. See
// native/CAPTURE_PINNING_SPIKE.md for the transport decision.
enum class SniStrategy {
    hostname_connect,          // dial by hostname; re-resolves (unpinned)
    ip_connect_with_host_header, // dial the validated IP, present authority
    custom_transport_required    // needs socket+TLS with explicit SNI
};
inline const char* sni_strategy_name(SniStrategy strategy) {
    switch (strategy) {
        case SniStrategy::hostname_connect: return "hostname_connect";
        case SniStrategy::ip_connect_with_host_header:
            return "ip_connect_with_host_header";
        case SniStrategy::custom_transport_required:
            return "custom_transport_required";
    }
    return "custom_transport_required";
}
inline bool host_is_ip_literal_name(const std::string& host) {
    return host.find(':') != std::string::npos || looks_like_numeric_host(host);
}
struct ConnectPlan {
    bool ok = false;
    NetworkReject reason = NetworkReject::invalid_url;
    ResolvedEndpoint endpoint;       // validated; valid only when ok
    std::string binding;             // endpoint_binding(endpoint) when ok
    std::string connect_address;     // first validated address (sorted)
    std::string authority;           // Host header / authority to present
    std::string server_name;         // TLS name to verify against
    bool use_proxy = false;
    bool host_is_ip_literal = false;
    SniStrategy sni_strategy = SniStrategy::custom_transport_required;
    // pinned=true claims connect_address is the validated IP the
    // transport dials AND (http, or an IP-literal https host whose cert
    // name equals that IP). is_genuinely_pinned() re-derives this from
    // the endpoint instead of trusting the flag.
    bool pinned = false;
    bool valid() const { return ok && endpoint.valid(); }
};
// Honesty rule, recomputed from the endpoint (a hand-edited plan that
// merely sets pinned=true on an https hostname, a hostname_connect
// strategy, a proxied plan, or an address outside the validated set
// still returns false).
inline bool is_genuinely_pinned(const ConnectPlan& plan) {
    if (!plan.ok || !plan.pinned || plan.use_proxy) return false;
    if (plan.sni_strategy != SniStrategy::ip_connect_with_host_header)
        return false;
    if (!plan.endpoint.valid() || plan.connect_address.empty()) return false;
    if (std::find(plan.endpoint.addresses.begin(), plan.endpoint.addresses.end(),
                  plan.connect_address) == plan.endpoint.addresses.end())
        return false;
    if (plan.server_name != plan.endpoint.host ||
        plan.authority != endpoint_authority(plan.endpoint))
        return false;
    if (!plan.endpoint.https) return true;
    // https: only an IP-literal host whose cert name equals the dialed IP.
    return host_is_ip_literal_name(plan.endpoint.host) &&
           plan.server_name == plan.endpoint.host &&
           plan.connect_address == plan.endpoint.host;
}
// Build a plan for an already-validated endpoint. Fails closed when the
// ProxyDnsDecision says local DNS validation does not apply to a capture
// probe (proxy resolves remotely, or the configuration is unknown), for
// the same reason HopLoop does. A non-probe proxied plan is returned
// unpinned with use_proxy=true: the proxy, not the local answer, chooses
// the far address. Rejected plans carry no endpoint/connect target.
inline bool plan_connect_endpoint(const ResolvedEndpoint& endpoint,
                                  const ProxyDnsDecision& proxy,
                                  ConnectPlan& out,
                                  NetworkReject* reason_out = nullptr) {
    out = ConnectPlan{};
    auto reject = [&](NetworkReject reason) {
        out = ConnectPlan{};
        out.reason = reason;
        if (reason_out) *reason_out = reason;
        return false;
    };
    if (!endpoint.valid()) return reject(NetworkReject::invalid_url);
    if (proxy.fail_closed_stop ||
        proxy.applicability == ProxyDnsApplicability::unknown_fail_closed)
        return reject(NetworkReject::proxy_resolution_inapplicable);
    bool use_proxy =
        proxy.applicability == ProxyDnsApplicability::proxy_resolves_remotely;
    if (!use_proxy && !proxy.local_dns_validation_applies)
        return reject(NetworkReject::proxy_resolution_inapplicable);
    out.ok = true;
    out.reason = NetworkReject::none;
    out.endpoint = endpoint;
    out.binding = endpoint_binding(endpoint);
    out.connect_address = endpoint.addresses.front(); // sorted order
    out.authority = endpoint_authority(endpoint);
    out.server_name = endpoint_server_name(endpoint);
    out.use_proxy = use_proxy;
    out.host_is_ip_literal = host_is_ip_literal_name(endpoint.host);
    if (use_proxy) {
        out.pinned = false;
        out.sni_strategy = (endpoint.https && !out.host_is_ip_literal)
            ? SniStrategy::custom_transport_required
            : SniStrategy::hostname_connect;
    } else if (!endpoint.https) {
        out.sni_strategy = SniStrategy::ip_connect_with_host_header;
        out.pinned = true;
    } else if (out.host_is_ip_literal &&
               out.connect_address == endpoint.host &&
               out.server_name == endpoint.host) {
        out.sni_strategy = SniStrategy::ip_connect_with_host_header;
        out.pinned = true;
    } else {
        // https by hostname (virtual-host SNI/cert name cannot follow an
        // IP connect through WinHTTP), or https IP-literal whose sorted
        // first address is not the literal the cert must name.
        out.sni_strategy = SniStrategy::custom_transport_required;
        out.pinned = false;
    }
    if (reason_out) *reason_out = NetworkReject::none;
    return true;
}
inline ConnectPlan plan_connect_endpoint(const ResolvedEndpoint& endpoint,
                                         const ProxyDnsDecision& proxy) {
    ConnectPlan plan;
    plan_connect_endpoint(endpoint, proxy, plan);
    return plan;
}
// plan_connect(url, resolved, proxy_decision): validate_public_target
// first (empty/mixed/non-public DNS, blocked/alternate hosts and
// IP-literal mismatch reject exactly as validate_public_target does),
// then the proxy fail-closed rule, mirroring make_hop_loop ordering.
inline bool plan_connect(const std::string& url,
                         const std::vector<std::string>& resolved,
                         const ProxyDnsDecision& proxy, ConnectPlan& out,
                         NetworkReject* reason_out = nullptr) {
    out = ConnectPlan{};
    ResolvedEndpoint endpoint;
    NetworkReject verdict = NetworkReject::invalid_url;
    if (!make_resolved_endpoint(url, resolved, endpoint, &verdict)) {
        out.reason = verdict;
        if (reason_out) *reason_out = verdict;
        return false;
    }
    return plan_connect_endpoint(endpoint, proxy, out, reason_out);
}
inline ConnectPlan plan_connect(const std::string& url,
                                const std::vector<std::string>& resolved,
                                const ProxyDnsDecision& proxy) {
    ConnectPlan plan;
    plan_connect(url, resolved, proxy, plan);
    return plan;
}

inline std::string probe_request_headers() {
    // A probe is intentionally anonymous: neither captured cookies,
    // Authorization nor a private/signed source-page Referer are forwarded.
    // The caller must disable automatic redirects and validate each hop.
    return "User-Agent: Mozilla/5.0\r\nRange: bytes=0-0\r\n"
           "Accept-Encoding: identity\r\n";
}
inline long long probe_response_size(unsigned status, const std::string& content_range,
                                     const std::string& content_length) {
    if (status != 200 && status != 206) return 0;
    auto parse_decimal = [](const std::string& raw) -> long long {
        std::string s = trim(raw);
        if (s.empty()) return 0;
        unsigned long long n = 0;
        for (char c : s) {
            if (c < '0' || c > '9') return 0;
            if (n > (1000000000000000ULL - unsigned(c - '0')) / 10) return 0;
            n = n * 10 + unsigned(c - '0');
        }
        return static_cast<long long>(n);
    };
    if (status == 206) {
        size_t slash = content_range.rfind('/');
        if (content_range.compare(0, 6, "bytes ") != 0 ||
            slash == std::string::npos || slash + 1 >= content_range.size()) return 0;
        size_t dash = content_range.find('-', 6);
        if (dash == std::string::npos || dash == 6 || dash >= slash - 1 ||
            content_range.find(' ', 6) != std::string::npos) return 0;
        std::string start = content_range.substr(6, dash - 6);
        std::string end = content_range.substr(dash + 1, slash - dash - 1);
        auto digits = [](const std::string& s) {
            return !s.empty() && std::all_of(s.begin(), s.end(),
                       [](char c) { return c >= '0' && c <= '9'; });
        };
        if (!digits(start) || !digits(end)) return 0;
        long long total = parse_decimal(content_range.substr(slash + 1));
        long long first_byte = parse_decimal(start), last_byte = parse_decimal(end);
        return total && first_byte <= last_byte && last_byte < total ? total : 0;
    }
    return parse_decimal(content_length);
}

inline std::string capture_ack(const std::string& message_id_json,
                               const std::string& task_id, const std::string& saved_filename) {
    // Never echo capture URL, referer, cookies, source page, replay headers or path.
    return "{\"id\":" + message_id_json + ",\"ok\":true,\"taskId\":" +
           json_quote(task_id) + ",\"filename\":" + json_quote(saved_filename) + "}";
}
inline std::string public_status(const std::vector<Json>& tasks) {
    // app/ipc.py /status publishes only task id, filename, status, progress
    // and queue. Native preview settings/paths and private preferences stay out.
    std::string out = "{\"ok\":true,\"tasks\":[";
    bool first_task = true;
    for (const Json& task : tasks) {
        if (task.type != Json::Type::object) continue;
        if (!first_task) out += ",";
        first_task = false;
        out += "{";
        bool first_field = true;
        for (const char* field : {"id", "filename", "status", "progress", "queue"}) {
            const Json* v = task.get(field);
            if (!v || (v->type != Json::Type::string &&
                       v->type != Json::Type::number &&
                       v->type != Json::Type::boolean)) continue;
            if (!first_field) out += ",";
            first_field = false;
            std::string text = field == std::string("filename") ? filename(v->text) :
                               clip(v->text, 200);
            out += json_quote(field);
            out += ":";
            // Encode as a string, not raw JSON from a potentially untrusted row.
            out += json_quote(text);
        }
        out += "}";
    }
    return out + "]}";
}
inline bool same_capture(const std::string& existing_url, const Capture& incoming) {
    // A captureId may only be reused for the *same* URL. Never dedup by URL
    // alone: a new deliberate capture of the same URL is a new request.
    return !incoming.capture_id.empty() && existing_url == incoming.url;
}

} // namespace capture_parity
