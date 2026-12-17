#pragma once

// Bounded, manual-redirect GET over download_pinned_hop.h.
//
// This is the small-link/grabber successor to the WinHTTP hostname connects:
// every hop goes through download_pinned_hop::fetch, which (1) opens a
// DEFAULT_PROXY session, (2) applies the caller's proxy configuration,
// (3) attests the effective per-URL route is direct, (4) resolves and
// validates the COMPLETE fresh address set according to provenance, and
// (5) dials only the validated IP literal while keeping the URL authority
// for Host, TLS SNI and certificate verification. There is no hostname
// fallback: any refusal ends the request.
//
// Provenance is source-aware and never guessed: `trusted_manual` must be
// true only when the caller can attest that the URL (and therefore every
// redirect target derived from it) originates from direct user input.
// Otherwise private/LAN destinations are refused (public-only). An
// ambiguous destination is refused, not assumed manual.
//
// Redirects are followed manually with a bounded budget, https->http
// downgrade rejection, and a fresh resolution/validation on every hop
// (download_pinned_hop resolves per call). Only `Location` is honoured;
// the caller's base headers are re-sent on every hop, so they must be
// hop-independent and credential-free (e.g. Range). A caller-supplied
// Referer is sent on the first hop and preserved only while the hop stays
// same-origin with the initial URL.
#include "download_pinned_hop.h"

#include <cstddef>
#include <functional>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace pinned_hop_fetch {

struct Request {
    std::wstring url;
    // Provenance of the URL and of every redirect target derived from it.
    // Private/LAN answers are permitted only when true.
    bool trusted_manual = false;
    std::wstring user_agent;
    // Headers for the initial request (and re-sent on same-origin hops).
    // Range, when wanted, is the caller's assessed value.
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    // Optional Referer value (not a header entry). See the file comment.
    std::wstring referer;
    std::function<bool(HINTERNET)> configure_session;
    // Required: the effective per-URL direct-route attestation.
    std::function<bool(HINTERNET, const std::wstring&)> proxy_route_direct;
    // Preferred complete route when set (direct, named proxy, unsupported).
    std::function<download_proxy_policy::RoutePlan(HINTERNET,
                                                   const std::wstring&)>
        proxy_route;
    // Test hook; production leaves this empty (real getaddrinfo).
    std::function<std::vector<std::string>(const std::string&, unsigned)> resolve;
    std::size_t max_redirects = 10;
    pinned_probe::Options options;
    // Called once per non-redirect response before any body byte. Returning
    // false refuses the body (the response headers are still reported).
    std::function<bool(unsigned, const std::map<std::string, std::string>&)>
        on_headers;
    std::function<bool(const char*, std::size_t)> on_body;
};

struct Result {
    bool ok = false;              // final response accepted and fully read
    bool header_accepted = false; // on_headers returned true for the final hop
    bool refused = false;         // policy/route/DNS/redirect refusal
    std::string refusal;          // reason for refused, or transport outcome
    unsigned http_status = 0;
    std::map<std::string, std::string> headers;
    std::wstring final_url;
    std::size_t redirects = 0;
    pinned_probe::Result transport; // last hop
};

inline Result fetch(const Request& request) {
    Result result;
    const std::wstring initial = request.url;
    std::wstring current = initial;
    if (!request.proxy_route && !request.proxy_route_direct) {
        result.refused = true;
        result.refusal = "invalid_request_or_route";
        return result;
    }
    for (std::size_t hop = 0;; ++hop) {
        download_pinned_hop::Request req;
        req.url = current;
        req.trusted_manual = request.trusted_manual;
        req.user_agent = request.user_agent;
        req.headers = request.headers;
        if (!request.referer.empty() &&
            (hop == 0 ||
             capture_parity::same_origin(
                 download_redirect::detail::narrow(initial),
                 download_redirect::detail::narrow(current))))
            req.headers.emplace_back(L"Referer", request.referer);
        req.configure_session = request.configure_session;
        req.proxy_route_direct = request.proxy_route_direct;
        req.proxy_route = request.proxy_route;
        req.resolve = request.resolve;
        req.options = request.options;

        unsigned status = 0;
        std::map<std::string, std::string> fields;
        bool redirect = false;
        bool header_ok = true;
        req.on_headers = [&](unsigned code, const auto& headers) {
            status = code;
            fields = headers;
            redirect = download_redirect::detail::is_redirect_status(int(code));
            if (redirect) return false; // assess the redirect without its body
            header_ok = request.on_headers ? request.on_headers(code, headers)
                                           : true;
            return header_ok;
        };
        req.on_body = [&](const char* data, std::size_t count) {
            return request.on_body ? request.on_body(data, count) : true;
        };

        auto response = download_pinned_hop::fetch(req);
        result.transport = response.transport;
        if (!response.refusal.empty()) {
            result.refused = true;
            result.refusal = response.refusal;
            result.http_status = status;
            result.headers = fields;
            return result;
        }
        result.http_status = status;
        result.headers = fields;

        if (redirect) {
            auto location = fields.find("location");
            if (location == fields.end()) {
                result.refused = true;
                result.refusal = "redirect_without_location";
                return result;
            }
            if (hop >= request.max_redirects) {
                result.refused = true;
                result.refusal = "redirect_budget_exhausted";
                return result;
            }
            capture_parity::RedirectResolution resolved =
                capture_parity::resolve_redirect_target(
                    download_redirect::detail::narrow(current), location->second);
            if (!resolved.ok) {
                result.refused = true;
                result.refusal = capture_parity::network_reject_name(
                    resolved.reason);
                return result;
            }
            capture_parity::Url from, to;
            if (!capture_parity::parse_url(
                    download_redirect::detail::narrow(current), from) ||
                !capture_parity::parse_url(resolved.url, to)) {
                result.refused = true;
                result.refusal = "invalid_url";
                return result;
            }
            if (from.https && !to.https) {
                result.refused = true;
                result.refusal = "https_downgrade";
                return result;
            }
            current = download_redirect::detail::wide(resolved.url);
            ++result.redirects;
            continue;
        }

        result.final_url = current;
        result.header_accepted = header_ok;
        result.ok = header_ok && response.transport.ok();
        result.refusal = !header_ok
            ? "header_refused"
            : (response.transport.ok()
                   ? std::string()
                   : pinned_probe::outcome_name(response.transport.outcome));
        return result;
    }
}

} // namespace pinned_hop_fetch
