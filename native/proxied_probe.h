#pragma once

// Separate proxied HTTP/1.1 transport for one GET.
//
// This transport exists so a configured proxy can be honoured without
// weakening the direct, DNS-pinned transport in pinned_probe.h:
//
//   * The only TCP connection is to the configured HTTP proxy. The proxy
//     host is an endpoint in its own right and is resolved normally; the
//     ORIGIN is never resolved by this client.
//   * https: the client sends "CONNECT origin:port HTTP/1.1" through the
//     proxy, requires a 2xx tunnel response, and only then runs the Schannel
//     handshake with the ORIGINAL origin hostname as SNI and certificate
//     identity. Certificate verification is never disabled (system roots in
//     production, a caller-owned memory store in tests).
//   * http: the request is sent in absolute-form through the proxy
//     ("GET http://origin/path HTTP/1.1") with the original Host header.
//   * Because the proxy resolves the origin, client-side target DNS pinning
//     does not apply on this transport. That is a real limitation, not a
//     claim of pinning: callers must keep the parity gate honest.
//   * There is NO fallback: proxy refusal/failure is surfaced as an outcome
//     and the request ends. No direct connection is attempted.
//   * Only plain HTTP proxies are supported (no TLS-to-proxy). Credentials
//     are refused here: the app configuration strips userinfo, and silently
//     ignoring them would be worse than failing closed.

#include "pinned_probe.h"

#include <map>
#include <string>

namespace proxied_probe {

struct Proxy {
    std::string host;
    unsigned port = 0;
    // Full value for Proxy-Authorization (e.g. "Basic ..."). Empty when the
    // proxy needs none. Must never contain CR/LF.
    std::string authorization;
    bool valid() const {
        return !host.empty() && port > 0 && port <= 65535;
    }
};

namespace proxy_detail {

inline bool connect_proxy(const Proxy& proxy, const pinned_probe::Options& options,
                          pinned_probe::Result& res, SOCKET& out) {
    addrinfo hints{};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* answer = nullptr;
    const std::string service = std::to_string(proxy.port);
    if (getaddrinfo(proxy.host.c_str(), service.c_str(), &hints, &answer) != 0 ||
        !answer) {
        res.wsa_error = WSAGetLastError();
        pinned_probe::detail::set_result(
            res, pinned_probe::Outcome::proxy_connect_failed, "proxy_resolve");
        return false;
    }
    bool connected = false;
    for (addrinfo* item = answer; item; item = item->ai_next) {
        SOCKET sock = socket(item->ai_family, item->ai_socktype, item->ai_protocol);
        if (sock == INVALID_SOCKET) continue;
        DWORD recv_timeout = static_cast<DWORD>(
            pinned_probe::clamp_ms(options.timeouts.recv_ms));
        setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO,
                   reinterpret_cast<const char*>(&recv_timeout),
                   sizeof(recv_timeout));
        DWORD send_timeout = static_cast<DWORD>(
            pinned_probe::clamp_ms(options.timeouts.send_ms));
        setsockopt(sock, SOL_SOCKET, SO_SNDTIMEO,
                   reinterpret_cast<const char*>(&send_timeout),
                   sizeof(send_timeout));
        if (pinned_probe::detail::connect_with_timeout(
                sock, item->ai_addr, int(item->ai_addrlen), options, res)) {
            out = sock;
            connected = true;
            break;
        }
        closesocket(sock);
    }
    freeaddrinfo(answer);
    if (!connected) {
        pinned_probe::detail::set_result(
            res, pinned_probe::Outcome::proxy_connect_failed, "proxy_connect");
        return false;
    }
    return true;
}

inline std::string tunnel_target(const std::string& server_name, unsigned port) {
    const bool ipv6 = server_name.find(':') != std::string::npos &&
                      server_name.front() != '[';
    return (ipv6 ? "[" + server_name + "]" : server_name) + ":" +
           std::to_string(port);
}

// Sends CONNECT and consumes exactly the proxy response header (one byte at a
// time so no tunneled byte can be swallowed). A 2xx is required; 407/403/...
// are surfaced as proxy_refused with the proxy's status.
inline bool establish_tunnel(SOCKET sock, const Proxy& proxy,
                             const std::string& target,
                             const pinned_probe::Options& options,
                             pinned_probe::Result& res) {
    std::string request = "CONNECT " + target + " HTTP/1.1\r\nHost: " + target +
                          "\r\n";
    if (!proxy.authorization.empty())
        request += "Proxy-Authorization: " + proxy.authorization + "\r\n";
    request += "Proxy-Connection: keep-alive\r\n\r\n";
    if (!pinned_probe::detail::send_raw(sock, request.data(), request.size(),
                                       options, res)) {
        res.outcome = pinned_probe::Outcome::proxy_tunnel_failed;
        return false;
    }
    std::string block;
    char byte = 0;
    while (block.size() < options.max_header_bytes) {
        int n = pinned_probe::detail::recv_raw(
            sock, &byte, 1, options, res, "proxy_connect");
        if (n < 0) {
            if (res.outcome != pinned_probe::Outcome::cancelled)
                res.outcome = pinned_probe::Outcome::proxy_tunnel_failed;
            return false;
        }
        if (n == 0) break;
        block.push_back(byte);
        if (block.size() >= 4 &&
            block.compare(block.size() - 4, 4, "\r\n\r\n") == 0)
            break;
    }
    pinned_probe::Result tunnel;
    if (!pinned_probe::detail::parse_status_and_headers(block, tunnel)) {
        pinned_probe::detail::set_result(
            res, pinned_probe::Outcome::proxy_tunnel_failed, "proxy_connect");
        return false;
    }
    res.http_status = tunnel.http_status;
    if (tunnel.http_status < 200 || tunnel.http_status >= 300) {
        pinned_probe::detail::set_result(
            res, pinned_probe::Outcome::proxy_refused, "proxy_connect");
        return false;
    }
    return true;
}

} // namespace proxy_detail

inline pinned_probe::Result proxy_get(
        bool https, const Proxy& proxy, const std::string& server_name,
        const std::string& authority, unsigned port, const std::string& path,
        const std::map<std::string, std::string>& headers,
        const pinned_probe::Options& options) {
    using namespace pinned_probe;
    Result res;
    res.server_name = server_name;
    if (proxy.valid())
        res.proxy_endpoint = proxy.host + ":" + std::to_string(proxy.port);

    // Validation first: refuse before touching the network.
    if (!proxy.valid() || proxy.host.find_first_of(" \t\r\n/\\@?#") !=
                              std::string::npos ||
        proxy.authorization.find_first_of("\r\n") != std::string::npos) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    // Proxy credentials are only sent in a CONNECT request, where they can
    // never reach the origin. A forward-proxied plain request would carry them
    // on the same connection a naive proxy might forward, so refuse instead.
    if (!https && !proxy.authorization.empty()) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    if (https && server_name.empty()) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    if (https && has_forbidden_chars(server_name)) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    if (https) {
        for (unsigned char c : server_name)
            if (c < 33 || c > 126) {
                detail::set_result(res, Outcome::invalid_argument, "validate");
                return res;
            }
    }
    if (authority.empty() || has_forbidden_chars(authority)) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    if (port == 0 || port > 65535) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    if (path.empty() || path[0] != '/' ||
        path.find('#') != std::string::npos || has_forbidden_chars(path)) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    for (const auto& [name, value] : headers) {
        std::string lname = lower_ascii(name);
        if (!valid_header_name(name) || value.size() > 8192 ||
            value.find_first_of("\r\n") != std::string::npos ||
            value.find('\0') != std::string::npos ||
            lname == "host" || lname == "content-length" ||
            lname == "transfer-encoding" || lname == "connection" ||
            lname == "proxy-authorization" || lname == "proxy-connection") {
            detail::set_result(res, Outcome::invalid_argument, "validate");
            return res;
        }
    }
    if (options.max_header_bytes == 0 || options.max_body_bytes == 0 ||
        options.max_header_bytes > 16 * 1024 * 1024 ||
        (!options.on_body && options.max_body_bytes > 64 * 1024 * 1024)) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    if (cancelled(options)) {
        detail::set_result(res, Outcome::cancelled, "validate");
        return res;
    }

    detail::WsaGuard wsa;
    WSADATA wsa_data{};
    if (WSAStartup(MAKEWORD(2, 2), &wsa_data) != 0) {
        res.wsa_error = WSAGetLastError();
        detail::set_result(res, Outcome::wsa_startup_failed, "wsa_startup");
        return res;
    }
    wsa.up = true;

    pinned_probe::detail::SocketGuard sock;
    if (!proxy_detail::connect_proxy(proxy, options, res, sock.sock)) return res;

    pinned_probe::detail::TlsConnection tls;
    if (https) {
        if (!proxy_detail::establish_tunnel(sock.sock, proxy,
                                     proxy_detail::tunnel_target(server_name, port),
                                     options, res))
            return res;
        if (!detail::acquire_client_cred(tls, options, res)) return res;
        if (!detail::tls_handshake(sock.sock, tls, server_name, options, res))
            return res;
        SECURITY_STATUS sc = QueryContextAttributesW(
            &tls.ctx.ctx, SECPKG_ATTR_STREAM_SIZES, &tls.sizes);
        if (sc != SEC_E_OK || tls.sizes.cbMaximumMessage == 0) {
            res.sc_error = sc;
            detail::set_result(res, Outcome::tls_handshake_failed, "handshake");
            return res;
        }
    }

    // https is tunneled, so the origin still receives origin-form. http goes
    // through the proxy in absolute-form with the original authority.
    const std::string target = https ? path : "http://" + authority + path;
    std::string request = detail::build_request(target, authority, headers);
    if (https) {
        if (!detail::tls_send_all(sock.sock, tls, request, options, res))
            return res;
    } else if (!detail::send_raw(sock.sock, request.data(), request.size(),
                                 options, res)) {
        return res;
    }
    return detail::read_response(sock.sock, https, tls, options, res);
}

} // namespace proxied_probe
