#pragma once

// Pure policy for deciding whether a *specific URL* may use a direct-only
// download transport. This does not query WinHTTP, PAC, WPAD, the registry or
// system settings. The caller must supply the effective route for this request
// after applying app AND system configuration and per-URL bypass, or attest
// an entirely static bypass-free direct WinHTTP session/default configuration.
//
// In particular, WinHttpOpen(DEFAULT_PROXY) with an empty app proxy setting,
// an empty WINHTTP_PROXY_INFO proxy name, or a raw bypass list is NOT proof of
// direct routing. An adapter must resolve the effective route or re-attest
// static direct settings for each initial URL, retry, reprobe, redirect and
// media URL; on lookup failure it must supply unknown/pac_error.
// A direct verdict is only a policy gate, not DNS pinning or a guarantee that
// the proxy configuration cannot change between selection and connection.

#include <string>
#include <string_view>

namespace download_proxy_policy {

enum class Route {
    unknown,
    direct,
    named_proxy,
    mixed_fallback,      // e.g. "PROXY host:port; DIRECT"
    pac_error,           // includes WPAD/auto-proxy resolution failure
    unsupported_bypass,  // bypass syntax cannot be evaluated for this URL
};

enum class Verdict { direct, proxied, unknown };

// One HTTP proxy endpoint. Only plain (non-TLS-to-proxy) HTTP proxies are
// representable: a proxy URL with any other scheme, credentials or path is
// refused by parse_proxy_endpoint rather than silently downgraded.
struct ProxyEndpoint {
    std::string host;
    unsigned port = 0;
    bool valid() const {
        return !host.empty() && port > 0 && port <= 65535 &&
               host.find_first_not_of(
                   "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-_:")
                   == std::string::npos;
    }
};

inline bool same_endpoint(const ProxyEndpoint& a, const ProxyEndpoint& b) {
    if (a.port != b.port || a.host.size() != b.host.size()) return false;
    for (std::size_t i = 0; i < a.host.size(); ++i) {
        char x = a.host[i], y = b.host[i];
        if (x >= 'A' && x <= 'Z') x = char(x - 'A' + 'a');
        if (y >= 'A' && y <= 'Z') y = char(y - 'A' + 'a');
        if (x != y) return false;
    }
    return true;
}

inline std::string_view trim_proxy(std::string_view text) {
    const char* ws = " \t\r\n";
    std::size_t first = text.find_first_not_of(ws);
    if (first == std::string_view::npos) return {};
    std::size_t last = text.find_last_not_of(ws);
    return text.substr(first, last - first + 1);
}

// Accepts "host:port" or "http://host:port" (a trailing "/" is ignored).
// Requires an explicit numeric port, an ASCII host without userinfo, and no
// path/query/fragment. Bracketed IPv6 literals are accepted. Anything else
// (https:// proxy, credentials, PAC-style tokens) is refused.
inline bool parse_proxy_endpoint(std::string_view raw, ProxyEndpoint& out) {
    std::string_view text = trim_proxy(raw);
    if (text.empty()) return false;
    if (text.size() >= 7 && text.substr(0, 7) == "http://") {
        text.remove_prefix(7);
    } else if (text.find("://") != std::string_view::npos) {
        return false; // https:// (TLS to proxy) or another scheme
    }
    if (!text.empty() && text.back() == '/') text.remove_suffix(1);
    if (text.empty() || text.front() == '/' || text.find('@') != std::string_view::npos ||
        text.find('/') != std::string_view::npos ||
        text.find('?') != std::string_view::npos ||
        text.find('#') != std::string_view::npos ||
        text.find('\\') != std::string_view::npos)
        return false;
    std::string_view host;
    std::string_view port_text;
    if (text.front() == '[') {
        std::size_t close = text.find(']');
        if (close == std::string_view::npos || close + 1 >= text.size() ||
            text[close + 1] != ':')
            return false;
        host = text.substr(1, close - 1);
        if (host.find(':') == std::string_view::npos) return false;
        port_text = text.substr(close + 2);
    } else {
        std::size_t colon = text.rfind(':');
        if (colon == std::string_view::npos || colon == 0) return false;
        host = text.substr(0, colon);
        port_text = text.substr(colon + 1);
        if (host.find(':') != std::string_view::npos) return false;
    }
    if (host.empty() || port_text.empty() || port_text.size() > 5) return false;
    unsigned port = 0;
    for (char c : port_text) {
        if (c < '0' || c > '9') return false;
        port = port * 10 + unsigned(c - '0');
    }
    if (port == 0 || port > 65535) return false;
    ProxyEndpoint parsed{std::string(host), port};
    if (!parsed.valid()) return false;
    out = parsed;
    return true;
}

// Chooses the single HTTP proxy that applies to a URL scheme from a WinHTTP
// proxy list ("host:port", "http=host:port;https=host:port", ...). Returns
// false for an ambiguous list, a DIRECT fallback, a PAC-style token, or when
// scheme-specific entries exist but none applies to this scheme. Never
// guesses a route from a partially understood list.
inline bool parse_proxy_list(std::string_view list, bool https,
                             ProxyEndpoint& out) {
    bool have_bare = false, have_scheme = false, saw_other_scheme = false;
    ProxyEndpoint bare, scheme;
    std::size_t pos = 0;
    while (pos < list.size()) {
        std::size_t end = list.find_first_of("; \t", pos);
        std::string_view token = list.substr(
            pos, end == std::string_view::npos ? std::string_view::npos : end - pos);
        pos = end == std::string_view::npos ? list.size() : end + 1;
        token = trim_proxy(token);
        if (token.empty()) continue;
        std::string lowered;
        lowered.reserve(token.size());
        for (char c : token)
            lowered.push_back(c >= 'A' && c <= 'Z' ? char(c - 'A' + 'a') : c);
        if (lowered == "direct") return false; // fallback list: never one route
        std::size_t eq = token.find('=');
        if (eq != std::string_view::npos) {
            std::string_view name = trim_proxy(token.substr(0, eq));
            std::string scheme_name;
            for (char c : name)
                scheme_name.push_back(c >= 'A' && c <= 'Z'
                                          ? char(c - 'A' + 'a') : c);
            if (scheme_name != "http" && scheme_name != "https") return false;
            ProxyEndpoint endpoint;
            if (!parse_proxy_endpoint(token.substr(eq + 1), endpoint)) return false;
            const bool applies = https ? scheme_name == "https"
                                       : scheme_name == "http";
            if (!applies) { saw_other_scheme = true; continue; }
            if (have_scheme && !same_endpoint(scheme, endpoint)) return false;
            scheme = endpoint;
            have_scheme = true;
        } else {
            ProxyEndpoint endpoint;
            if (!parse_proxy_endpoint(token, endpoint)) return false;
            if (have_bare && !same_endpoint(bare, endpoint)) return false;
            bare = endpoint;
            have_bare = true;
        }
    }
    if (have_scheme && have_bare && !same_endpoint(scheme, bare)) return false;
    if (have_scheme) { out = scheme; return true; }
    if (have_bare) { out = bare; return true; }
    (void)saw_other_scheme;
    return false; // nothing applies: do not infer direct or proxy
}

// Conservative evaluation of a WinHTTP/IE-style bypass list for ONE host.
// `unknown` means the syntax or host class is outside the deliberately small
// supported subset; callers must then refuse rather than guess.
enum class BypassState { no_match, match, unknown };

inline std::string lowercase_ascii(std::string text) {
    for (char& c : text)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return text;
}

// Host of an already-supported http(s) URL, lower-cased, without brackets for
// IPv6 and without a port. Userinfo is rejected by supported_url.
inline std::string url_host(std::string_view url) {
    const size_t start = url.substr(0, 7) == "http://" ? 7 :
                         url.substr(0, 8) == "https://" ? 8 : 0;
    if (!start) return {};
    const size_t end = url.find_first_of("/?#", start);
    std::string_view authority = url.substr(
        start, end == std::string_view::npos ? std::string_view::npos : end - start);
    if (!authority.empty() && authority.front() == '[') {
        size_t close = authority.find(']');
        if (close == std::string_view::npos) return {};
        return lowercase_ascii(std::string(authority.substr(1, close - 1)));
    }
    size_t colon = authority.rfind(':');
    if (colon != std::string_view::npos) authority = authority.substr(0, colon);
    return lowercase_ascii(std::string(authority));
}

inline bool is_ip_literal_text(const std::string& host) {
    // Parsed explicitly in the transport; here a conservative textual test
    // only distinguishes IPv4 dotted quads and colon-containing IPv6.
    if (host.find(':') != std::string::npos) return true;
    int dots = 0;
    for (char c : host) {
        if (c == '.') ++dots;
        else if (c < '0' || c > '9') return false;
    }
    return dots == 3;
}

inline BypassState bypass_state(const std::string& host,
                                std::string_view bypass) {
    BypassState combined = BypassState::no_match;
    size_t pos = 0;
    while (pos < bypass.size()) {
        size_t end = bypass.find_first_of(";, \t\r\n", pos);
        std::string_view raw = bypass.substr(
            pos, end == std::string_view::npos ? std::string_view::npos : end - pos);
        pos = end == std::string_view::npos ? bypass.size() : end + 1;
        std::string token = lowercase_ascii(std::string(trim_proxy(raw)));
        if (token.empty()) continue;
        BypassState state = BypassState::unknown;
        if (token == "*") {
            state = BypassState::match;
        } else if (token == "<local>") {
            if (host == "localhost" || host == "::1" ||
                (is_ip_literal_text(host) && host.rfind("127.", 0) == 0))
                state = BypassState::match;
            else if (host.find(':') != std::string::npos)
                state = BypassState::unknown; // non-loopback IPv6
            else if (!is_ip_literal_text(host) && host.find('.') == std::string::npos)
                state = BypassState::match; // single-label local name
            else
                state = BypassState::no_match;
        } else if (token.size() > 2 && token.rfind("*.", 0) == 0) {
            const std::string suffix = token.substr(1); // ".suffix"
            state = (host == suffix.substr(1) ||
                     (host.size() > suffix.size() &&
                      host.compare(host.size() - suffix.size(), suffix.size(),
                                   suffix) == 0))
                ? BypassState::match : BypassState::no_match;
        } else if (token.size() > 1 && token[0] == '.') {
            state = (host == token.substr(1) ||
                     (host.size() > token.size() &&
                      host.compare(host.size() - token.size(), token.size(),
                                   token) == 0))
                ? BypassState::match : BypassState::no_match;
        } else if (token.find_first_of(":/=<>[]") != std::string::npos) {
            state = BypassState::unknown; // ports, schemes, unsupported syntax
        } else if (is_ip_literal_text(token)) {
            state = token == host ? BypassState::match : BypassState::no_match;
        } else if (token.find('*') != std::string::npos ||
                   token.find('?') != std::string::npos) {
            state = BypassState::unknown; // wildcards other than *.suffix
        } else {
            state = token == host ? BypassState::match : BypassState::no_match;
        }
        if (state == BypassState::unknown) return state;
        if (state == BypassState::match) combined = state;
    }
    return combined;
}

struct EffectiveDecision {
    // Exact URL checked (not merely its host).
    std::string url;
    Route route = Route::unknown;
    // Set only for an authoritative per-URL result or a static bypass-free
    // configuration where the same route applies to every URL. The decision
    // remains bound to the exact requested URL.
    bool effective_per_url = false;
    // Independent attestation that this URL's *selected* route is direct.
    // A NO_PROXY session chosen by the app, an empty proxy string or a
    // bypass pattern that might match is not sufficient on its own.
    bool direct_confirmed = false;
    // Optional raw diagnostics; nonempty proxy names contradict direct.
    // Bypass syntax is not parsed here: only an already-confirmed direct
    // route may pass when a bypass list is present.
    std::string proxy_list;
    std::string bypass_list;
    // Informational only; empty does not mean there is no system proxy.
    std::string app_proxy_url;
    // Filled only when route == named_proxy and the effective static proxy
    // list resolves to exactly one plain HTTP proxy for this URL's scheme.
    ProxyEndpoint proxy_endpoint;
};

inline bool supported_url(std::string_view url) {
    const size_t start = url.substr(0, 7) == "http://" ? 7 :
                         url.substr(0, 8) == "https://" ? 8 : 0;
    if (!start || url.size() == start) return false;
    const size_t end = url.find_first_of("/?#", start);
    const auto authority = url.substr(start, end == std::string_view::npos
                                                ? end : end - start);
    if (authority.empty() || authority.find('@') != std::string_view::npos)
        return false;
    for (unsigned char c : url) {
        if (c <= 32 || c >= 127 || c == '\\' || c == '#') return false;
    }
    return true;
}

inline Verdict classify(std::string_view requested_url,
                        const EffectiveDecision& decision) {
    // Exact binding avoids reusing a direct decision after a URL/path/query,
    // port, scheme or redirect change. No lossy URL normalisation here.
    if (!supported_url(requested_url) || decision.url != requested_url ||
        !decision.effective_per_url)
        return Verdict::unknown;

    switch (decision.route) {
    case Route::named_proxy:
        return Verdict::proxied;
    case Route::direct:
        // A raw proxy name contradicts an alleged direct selection; neither
        // the bypass list nor the app's empty proxy setting can override it.
        return decision.direct_confirmed && decision.proxy_list.empty()
                   ? Verdict::direct : Verdict::unknown;
    case Route::mixed_fallback:
    case Route::pac_error:
    case Route::unsupported_bypass:
    case Route::unknown:
        return Verdict::unknown;
    }
    return Verdict::unknown;
}

inline bool permits_direct_only(std::string_view requested_url,
                                const EffectiveDecision& decision) {
    return classify(requested_url, decision) == Verdict::direct;
}

// What a download hop should actually do for one exact URL. `unsupported`
// must be refused by every caller: it is never silently treated as direct or
// as "proxy anyway".
struct RoutePlan {
    enum class Kind { unsupported, direct, named_proxy };
    Kind kind = Kind::unsupported;
    ProxyEndpoint proxy;
    std::string reason;
    std::string url;
};

// Forward proxies and CONNECT-by-name choose the origin address themselves.
// They cannot enforce the public-only address policy on a browser's behalf,
// even if the same hostname resolved to public addresses locally.
inline RoutePlan for_job(RoutePlan route, std::string_view requested_url,
                         bool trusted_manual) {
    if (route.url.empty() || route.url != requested_url ||
        (route.kind == RoutePlan::Kind::named_proxy &&
         (!trusted_manual || !route.proxy.valid())))
        return {RoutePlan::Kind::unsupported, {}, "unsupported_proxy_route", {}};
    return route;
}

inline RoutePlan plan(std::string_view requested_url,
                      const EffectiveDecision& decision) {
    RoutePlan result;
    const Verdict verdict = classify(requested_url, decision);
    result.url = requested_url;
    if (verdict == Verdict::direct) {
        result.kind = RoutePlan::Kind::direct;
        return result;
    }
    if (verdict == Verdict::proxied && decision.proxy_endpoint.valid()) {
        result.kind = RoutePlan::Kind::named_proxy;
        result.proxy = decision.proxy_endpoint;
        return result;
    }
    result.reason = verdict == Verdict::proxied
        ? "unsupported_proxy_endpoint" : "unsupported_proxy_route";
    return result;
}

} // namespace download_proxy_policy
