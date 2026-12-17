#pragma once

// One direct, DNS-pinned streaming GET. This is a transport boundary, NOT a
// replacement for fetch_download: its caller must still implement redirects,
// range/validator assessment, reset barriers and checkpoint semantics. No
// hostname-based fallback exists here. A fresh call re-resolves every answer.
//
// A per-URL route callback may instead select a configured named HTTP proxy.
// That uses the separate proxied_probe.h transport: it connects only to the
// proxy, tunnels https with CONNECT to the origin hostname and then performs
// TLS with the original SNI/certificate identity. The proxy resolves the
// origin, so client-side target DNS pinning does not apply there (stated
// honestly in Result::proxied). There is no automatic fallback between the
// direct and proxied transports.
#include "download_proxy_policy.h"
#include "download_redirect.h"
#include "pinned_probe.h"
#include "proxied_probe.h"

#include <map>

namespace download_pinned_hop {

struct Request {
    std::wstring url;
    bool trusted_manual = false;
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    std::wstring user_agent = L"MyDM Native/0.1";
    DWORD access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    std::function<bool(HINTERNET)> configure_session;
    // Required: production must provide the same per-URL direct-only gate
    // installed on transfer attempts (after configure_session/apply_proxy).
    std::function<bool(HINTERNET, const std::wstring&)> proxy_route_direct;
    // Preferred over proxy_route_direct when set: the complete per-URL route.
    // named_proxy selects the separate proxied transport; unsupported refuses.
    std::function<download_proxy_policy::RoutePlan(HINTERNET,
                                                   const std::wstring&)>
        proxy_route;
    std::function<std::vector<std::string>(const std::string&, unsigned)> resolve;
    std::function<bool(unsigned, const std::map<std::string, std::string>&)> on_headers;
    std::function<bool(const char*, std::size_t)> on_body;
    pinned_probe::Options options;
};

struct Result {
    pinned_probe::Result transport;
    capture_parity::NetworkReject network_reject = capture_parity::NetworkReject::none;
    std::string refusal;
    // True when the named-proxy transport was used. In that case the proxy
    // resolved the origin; no client-side target DNS validation or pinning
    // is claimed. False means the direct pinned transport ran.
    bool proxied = false;
};

inline Result fetch(const Request& request) {
    Result result;
    capture_parity::Url url;
    const std::string text = download_redirect::detail::narrow(request.url);
    if (!capture_parity::parse_url(text, url) ||
        (!request.proxy_route && !request.proxy_route_direct) ||
        !request.on_headers || !request.on_body || request.options.use_proxy ||
        request.access_type != WINHTTP_ACCESS_TYPE_DEFAULT_PROXY) {
        result.refusal = "invalid_request_or_route";
        return result;
    }
    // No socket (including a fixture socket) before the configured route is
    // attested. Opening a session does not contact the target.
    download_redirect::detail::InternetHandle session;
    session.h = WinHttpOpen(
        request.user_agent.empty() ? L"MyDM Native/0.1" : request.user_agent.c_str(),
        request.access_type, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    if (!session.h) {
        result.refusal = "session_open_failed";
        return result;
    }
    if (request.configure_session && !request.configure_session(session.h)) {
        result.refusal = "configure_session_failed";
        return result;
    }
    download_proxy_policy::RoutePlan route;
    if (request.proxy_route) {
        route = download_proxy_policy::for_job(
            request.proxy_route(session.h, request.url), text, request.trusted_manual);
    } else if (request.proxy_route_direct(session.h, request.url)) {
        route.kind = download_proxy_policy::RoutePlan::Kind::direct;
    }
    if (route.kind == download_proxy_policy::RoutePlan::Kind::unsupported) {
        result.refusal = "unsupported_proxy_route";
        return result;
    }

    if (capture_parity::is_alternate_numeric_host(url.host)) {
        result.network_reject = capture_parity::NetworkReject::alternate_numeric_host;
        result.refusal = capture_parity::network_reject_name(result.network_reject);
        return result;
    }
    std::string connect_address;
    if (route.kind == download_proxy_policy::RoutePlan::Kind::direct) {
        const auto answers = request.resolve
            ? request.resolve(url.host, url.port)
            : download_redirect::detail::resolve_host(url.host, url.port);
        result.network_reject = request.trusted_manual
            ? download_redirect::detail::validate_manual_target(text, answers)
            : capture_parity::validate_public_target(text, answers);
        if (result.network_reject != capture_parity::NetworkReject::none) {
            result.refusal = capture_parity::network_reject_name(result.network_reject);
            return result;
        }
        if (answers.empty()) {
            result.refusal = "invalid_dns_address";
            return result;
        }
        connect_address = answers.front();
    }

    // The validated literal is the only connect argument: pinned_get uses
    // inet_pton, never getaddrinfo. The URL name remains Host and TLS SNI /
    // certificate identity, including on redirects if the caller calls again.
    const std::size_t scheme_end = text.find("://") + 3;
    const std::size_t authority_end = text.find_first_of("/?#", scheme_end);
    const std::string authority = text.substr(
        scheme_end, authority_end == std::string::npos
                        ? std::string::npos : authority_end - scheme_end);
    std::string path = authority_end == std::string::npos ? "/"
        : text[authority_end] == '/' ? text.substr(authority_end)
        : "/" + text.substr(authority_end);
    const auto fragment = path.find('#');
    if (fragment != std::string::npos) path.erase(fragment);
    if (path.empty()) path = "/";
    std::map<std::string, std::string> headers;
    for (const auto& [name, value] : request.headers) {
        const std::wstring lower = download_redirect::detail::ascii_lower(name);
        // Range and If-Range are generated by fetch_download, not copied
        // blindly from capture state. Preserve them when the caller passes
        // assessed request headers; refuse unsafe framing/auth overrides.
        if (!download_redirect::detail::header_token_ok(name, value) ||
            (download_redirect::detail::droppable_header(name) &&
             lower != L"range" && lower != L"if-range") ||
            lower == L"accept-encoding") {
            result.refusal = "invalid_headers";
            return result;
        }
        const std::string key = download_redirect::detail::narrow(name);
        const std::string v = download_redirect::detail::narrow(value);
        for (const auto& [existing, unused] : headers) {
            (void)unused;
            if (pinned_probe::lower_ascii(existing) ==
                pinned_probe::lower_ascii(key)) {
                result.refusal = "duplicate_headers";
                return result;
            }
        }
        if (key.empty() || (value.size() && v.empty())) {
            result.refusal = "invalid_headers";
            return result;
        }
        headers.emplace(key, v);
    }
    bool have_user_agent = false;
    for (const auto& [name, unused] : headers) {
        (void)unused;
        if (pinned_probe::lower_ascii(name) == "user-agent")
            have_user_agent = true;
    }
    if (!have_user_agent)
        headers.emplace("User-Agent", download_redirect::detail::narrow(
            request.user_agent.empty() ? L"MyDM Native/0.1" : request.user_agent));
    auto options = request.options;
    options.on_headers = request.on_headers;
    options.on_body = request.on_body;
    if (route.kind == download_proxy_policy::RoutePlan::Kind::named_proxy) {
        // The proxy resolves the origin; no client DNS validation or pinning
        // is claimed for this hop.
        result.proxied = true;
        proxied_probe::Proxy proxy;
        proxy.host = route.proxy.host;
        proxy.port = route.proxy.port;
        result.transport = proxied_probe::proxy_get(
            url.https, proxy, url.host, authority, url.port, path, headers,
            options);
        if (result.transport.outcome == pinned_probe::Outcome::proxy_refused ||
            result.transport.outcome == pinned_probe::Outcome::proxy_connect_failed ||
            result.transport.outcome == pinned_probe::Outcome::proxy_tunnel_failed)
            result.refusal = pinned_probe::outcome_name(result.transport.outcome);
        return result;
    }
    options.direct_only_attested = true;
    result.transport = pinned_probe::pinned_get(
        url.https, connect_address, url.host, authority, url.port, path,
        headers, options);
    return result;
}

} // namespace download_pinned_hop
