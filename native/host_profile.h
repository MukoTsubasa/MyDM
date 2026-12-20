// Learned per-host download facts. Stores hostnames and small facts only:
// never URLs, paths, query strings, tokens, cookies or header values.
#pragma once
#include <algorithm>
#include <cstdlib>
#include <string>
#include <vector>

namespace host_profile {

inline constexpr long long kTtlMs = 30LL * 24 * 3600 * 1000;
inline constexpr int kMaxRows = 256;

enum class Tri { unknown = -1, no = 0, yes = 1 };

inline Tri observed(bool value) { return value ? Tri::yes : Tri::no; }

// A definite answer is never overwritten by a later ambiguous one.
inline Tri merge(Tri stored, Tri fresh) {
    if (fresh == Tri::unknown) return stored;
    if (stored == Tri::unknown) return fresh;
    return stored;
}

inline char tri_char(Tri value) {
    return value == Tri::yes ? '1' : value == Tri::no ? '0' : '-';
}
inline Tri char_tri(char value) {
    return value == '1' ? Tri::yes : value == '0' ? Tri::no : Tri::unknown;
}

struct Facts {
    Tri needs_referer = Tri::unknown;
    Tri needs_origin = Tri::unknown;
    Tri needs_cookie = Tri::unknown;
    Tri ua_sensitive = Tri::unknown;
    Tri range_supported = Tri::unknown;
    Tri validators_present = Tri::unknown;
    int safe_connections = 0;      // 0 = unknown
    double link_lifetime_ms = 0;   // EWMA of age at expiry
    long long successes = 0;
    long long failures = 0;
    long long updated_ms = 0;
};

struct Probe {
    bool ok = false;
    bool sent_referer = false, sent_origin = false;
    bool sent_cookie = false, sent_ua = false;
};

// The minimal working set from a bounded sequence of probes: a header is
// marked necessary when a successful probe sent it. Unknown stays unknown.
inline Facts infer_necessity(Facts base, const std::vector<Probe>& probes) {
    for (const Probe& probe : probes) {
        if (!probe.ok) continue;
        base.needs_referer = merge(base.needs_referer, observed(probe.sent_referer));
        base.needs_origin = merge(base.needs_origin, observed(probe.sent_origin));
        base.needs_cookie = merge(base.needs_cookie, observed(probe.sent_cookie));
        base.ua_sensitive = merge(base.ua_sensitive, observed(probe.sent_ua));
    }
    return base;
}

inline double ewma(double old, double sample, double alpha = 0.3) {
    if (old <= 0.0) return sample;
    return old * (1.0 - alpha) + sample * alpha;
}

inline bool expired(long long updated_ms, long long now_ms, long long ttl_ms) {
    return updated_ms <= 0 || now_ms - updated_ms > ttl_ms;
}

inline bool cooldown_ready(long long now_ms, long long last_ms,
                           long long cooldown_ms) {
    return last_ms <= 0 || now_ms - last_ms >= cooldown_ms;
}

inline int bounded_rows(int count, int cap) {
    return std::max(0, std::min(count, cap));
}

// Compact, hostname-free-of-secrets encoding: one fixed field per fact.
inline std::string serialize(const Facts& f) {
    std::string out;
    out += tri_char(f.needs_referer); out += tri_char(f.needs_origin);
    out += tri_char(f.needs_cookie); out += tri_char(f.ua_sensitive);
    out += tri_char(f.range_supported); out += tri_char(f.validators_present);
    out += '|' + std::to_string(f.safe_connections);
    out += '|' + std::to_string(static_cast<long long>(f.link_lifetime_ms));
    out += '|' + std::to_string(f.successes);
    out += '|' + std::to_string(f.failures);
    out += '|' + std::to_string(f.updated_ms);
    return out;
}

inline bool parse(const std::string& text, Facts& out) {
    if (text.size() < 6) return false;
    out.needs_referer = char_tri(text[0]);
    out.needs_origin = char_tri(text[1]);
    out.needs_cookie = char_tri(text[2]);
    out.ua_sensitive = char_tri(text[3]);
    out.range_supported = char_tri(text[4]);
    out.validators_present = char_tri(text[5]);
    std::vector<long long> numbers;
    std::size_t pos = 6;
    while (pos < text.size()) {
        if (text[pos] == '|') { ++pos; continue; }
        char* end = nullptr;
        const long long value = std::strtoll(text.c_str() + pos, &end, 10);
        if (end == text.c_str() + pos) return false;
        numbers.push_back(value);
        pos = std::size_t(end - text.c_str());
    }
    if (numbers.size() != 5) return false;
    out.safe_connections = static_cast<int>(numbers[0]);
    out.link_lifetime_ms = static_cast<double>(numbers[1]);
    out.successes = numbers[2];
    out.failures = numbers[3];
    out.updated_ms = numbers[4];
    return true;
}

} // namespace host_profile
