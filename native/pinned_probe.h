#pragma once

// Raw-sockets (+ Schannel for https) pinned probe transport — PROTOTYPE.
//
// This header implements the Option-3 probe transport from
// native/CAPTURE_PINNING_SPIKE.md ("raw sockets + Schannel with explicit
// SNI"), restricted to ONE HTTP/1.1 GET over a DIRECT connection. Probe
// callers use bounded in-memory bodies; an optional callback streams decoded
// chunks, but this is not yet an integrated download transport:
//
//   * The caller supplies a validated IP literal (e.g.
//     capture_parity::ConnectPlan::connect_address). This header NEVER
//     resolves a name: a non-IP-literal connect target is refused before
//     any socket is opened, so there is no second DNS lookup and no
//     TOCTOU window between validation and dialing.
//   * For https, the Schannel handshake uses the caller-supplied server
//     name as the InitializeSecurityContext target name, i.e. as both
//     the TLS SNI and the name the server certificate is verified
//     against. The dialed IP and the authenticated name are therefore
//     chosen independently — which is exactly the split WinHTTP cannot
//     express (see CAPTURE_PINNING_SPIKE.md).
//   * The HTTP request always carries "Host: <authority>" and
//     "Connection: close". One request per socket; no pooling, no
//     redirects (the caller re-plans every hop), no HTTP/2 or HTTP/3.
//   * There is NO proxy support of any kind. A caller that cannot attest
//     the transport is direct-only must not use this header for probes:
//     plan-based entry points require Options::direct_only_attested and
//     Options::use_proxy=false, and refuse otherwise (fail closed).
//   * Certificate verification is never disabled. Automatic mode relies
//     on Schannel's validation against the system roots for the target
//     name (SEC_E_WRONG_PRINCIPAL / SEC_E_UNTRUSTED_ROOT /
//     SEC_E_CERT_EXPIRED are mapped to distinct outcomes). When (and
//     only when) the caller supplies Options::extra_root_store — a
//     caller-owned HCERTSTORE, intended for tests to hold a throwaway
//     root in a MEMORY store — the credential is acquired with
//     SCH_CRED_MANUAL_CRED_VALIDATION and the presented chain is
//     validated BEFORE any request bytes are sent: first with
//     CertGetCertificateChain (hAdditionalStore = that store) plus
//     CertVerifyCertificateChainPolicy(CERT_CHAIN_POLICY_SSL) for the
//     target name, and — because the chain engine will not anchor at a
//     memory-store-only root (CERT_E_UNTRUSTEDROOT; verified
//     empirically) — with an explicit fallback that checks the leaf
//     name (SAN/CN), validity window and server-auth EKU and walks a
//     signature chain to a byte-identical anchor in that store.
//     SCH_CRED_RESTRICTED_ROOTS/hRootStore was also tried and is
//     honoured only for server credentials, not client ones (also
//     verified empirically). Nothing in this header adds a
//     certificate to any system or user store. This prototype
//     negotiates TLS 1.2 only.
//   * ALPN: no ALPN extension is sent by default (HTTP/1.1 only, no
//     negotiation). Options::request_alpn_http11 opts into a
//     SCH_CREDENTIALS/TLS_PARAMETERS credential offering only
//     "http/1.1"; if that credential cannot be acquired on this
//     Windows build the call fails closed (it does not silently retry
//     without ALPN). Result::alpn_negotiated stays empty unless ALPN
//     was offered, in which case a completed handshake is reported as
//     "http/1.1" offered-and-accepted-or-ignored (Schannel does not
//     expose a portable negotiated-id query through this prototype).
//
// Link requirements (main.cpp integration must add these): ws2_32,
// secur32 (or sspicli), crypt32. This header is not yet included by
// main.cpp; see the prototype-outcome section of
// native/CAPTURE_PINNING_SPIKE.md for integration steps and gaps.

#include "capture_parity.h"

#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#ifndef SECURITY_WIN32
#define SECURITY_WIN32 1
#endif
#include <sspi.h>
#define SCHANNEL_USE_BLACKLISTS
#include <schannel.h>
#include <wincrypt.h>

#include <atomic>
#include <cctype>
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <limits>
#include <map>
#include <string>
#include <utility>
#include <vector>

namespace pinned_probe {

enum class Outcome {
    ok,
    refused_proxy,
    refused_not_attested,
    invalid_argument,
    cancelled,
    timeout,
    wsa_startup_failed,
    connect_failed,
    proxy_connect_failed,
    proxy_refused,
    proxy_tunnel_failed,
    tls_handshake_failed,
    cert_expired,
    cert_wrong_name,
    cert_untrusted,
    cert_revoked,
    cert_invalid,
    send_failed,
    recv_failed,
    response_too_large,
    callback_failed,
    malformed_response,
};

inline const char* outcome_name(Outcome outcome) {
    switch (outcome) {
        case Outcome::ok: return "ok";
        case Outcome::refused_proxy: return "refused_proxy";
        case Outcome::refused_not_attested: return "refused_not_attested";
        case Outcome::invalid_argument: return "invalid_argument";
        case Outcome::cancelled: return "cancelled";
        case Outcome::timeout: return "timeout";
        case Outcome::wsa_startup_failed: return "wsa_startup_failed";
        case Outcome::connect_failed: return "connect_failed";
        case Outcome::proxy_connect_failed: return "proxy_connect_failed";
        case Outcome::proxy_refused: return "proxy_refused";
        case Outcome::proxy_tunnel_failed: return "proxy_tunnel_failed";
        case Outcome::tls_handshake_failed: return "tls_handshake_failed";
        case Outcome::cert_expired: return "cert_expired";
        case Outcome::cert_wrong_name: return "cert_wrong_name";
        case Outcome::cert_untrusted: return "cert_untrusted";
        case Outcome::cert_revoked: return "cert_revoked";
        case Outcome::cert_invalid: return "cert_invalid";
        case Outcome::send_failed: return "send_failed";
        case Outcome::recv_failed: return "recv_failed";
        case Outcome::response_too_large: return "response_too_large";
        case Outcome::callback_failed: return "callback_failed";
        case Outcome::malformed_response: return "malformed_response";
    }
    return "malformed_response";
}

struct Timeouts {
    int connect_ms = 5000;
    int send_ms = 5000;
    int recv_ms = 5000;
};

inline size_t clamp_ms(int ms) {
    if (ms <= 0) return 5000;
    if (ms > 120000) return 120000;
    return static_cast<size_t>(ms);
}

struct Options {
    Timeouts timeouts;
    // Bounds for response headers and decoded body bytes. Exceeding either
    // is a fail-closed response_too_large outcome (headers/status collected
    // so far are still reported, with truncated=true). Streaming callers may
    // set a large body cap without retaining the entire body in memory.
    size_t max_header_bytes = 64 * 1024;
    size_t max_body_bytes = 1024 * 1024;
    // Optional streaming mode. The header callback runs before ANY response
    // body is passed to on_body, so callers can reject redirects and unsafe
    // ranges without touching a file. When on_body is present, no body is
    // accumulated in Result; max_body_bytes bounds the total decoded bytes.
    // Callbacks returning false stop the request (no hostname fallback).
    std::function<bool(unsigned, const std::map<std::string, std::string>&)>
        on_headers;
    std::function<bool(const char*, size_t)> on_body;
    // Cancellation: polled between connect waits and recv calls.
    const std::atomic<bool>* stop_flag = nullptr;
    const bool* stop_flag_bool = nullptr;
    // This transport is direct-only BY CONSTRUCTION (it dials an IP
    // literal with a plain socket). use_proxy=true is therefore always
    // refused. Plan-based entry points additionally require
    // direct_only_attested=true: the caller attesting that its
    // ProxyDnsDecision/ConnectPlan was built for a direct transport.
    bool use_proxy = false;
    bool direct_only_attested = false;
    // Offer ALPN "http/1.1" via SCH_CREDENTIALS/TLS_PARAMETERS.
    bool request_alpn_http11 = false;
    // TEST-ONLY trust injection: caller-owned store (typically a memory
    // store holding one throwaway root). Non-null enables manual
    // credential validation; production probe paths must leave this
    // null so Schannel validates against the system roots. The store
    // is never modified, closed or added to by this header.
    HCERTSTORE extra_root_store = nullptr;
};

struct Result {
    Outcome outcome = Outcome::invalid_argument;
    unsigned http_status = 0;
    std::map<std::string, std::string> headers; // lower-cased names
    std::string body;                           // binary-safe, decoded
    bool response_complete = false;
    bool truncated = false;
    // Diagnostics. failed_stage is one of: validate, wsa_startup,
    // connect, acquire_credentials, handshake, manual_cert_validation,
    // send, recv, parse.
    std::string failed_stage;
    DWORD win32_error = 0;
    SECURITY_STATUS sc_error = 0;
    int wsa_error = 0;
    // Certificate failure classification (empty on success):
    // "expired" | "wrong_name" | "untrusted" | "revoked" | "invalid".
    std::string cert_class;
    DWORD cert_status_bits = 0; // chain-policy dwError / trust bits
    std::string alpn_offered;
    std::string alpn_negotiated;
    std::string connect_ip;
    std::string server_name;
    // "host:port" of the HTTP proxy when the proxied transport was used.
    // In that mode the proxy (not this client) resolves the origin, so
    // client-side target DNS pinning does not apply.
    std::string proxy_endpoint;
    bool ok() const { return outcome == Outcome::ok; }
};

// ---- Certificate-error classification -----------------------------------
// Maps Schannel SECURITY_STATUS values and CertChain trust/policy errors
// onto the distinct cert_class strings above. Pure functions so tests
// (and future unit tests) can pin the mapping without a live server.

inline std::string cert_class_from_schannel_status(SECURITY_STATUS sc) {
    switch (sc) {
        case SEC_E_WRONG_PRINCIPAL: return "wrong_name";
        case SEC_E_CERT_EXPIRED:
        case SEC_E_TIME_SKEW: return "expired";
        case SEC_E_UNTRUSTED_ROOT:
        case SEC_E_CERT_UNKNOWN: return "untrusted";
        default: return "";
    }
}

// dw_error combines a policy HRESULT (CERT_E_*, 0x800Bxxxx) and/or
// CERT_TRUST_* status bits; either encoding classifies.
inline std::string cert_class_from_chain_error(DWORD dw_error) {
    if (dw_error == ERROR_SUCCESS) return "";
    if (dw_error == DWORD(CERT_E_CN_NO_MATCH)) return "wrong_name";
    if (dw_error == DWORD(CERT_E_EXPIRED)) return "expired";
    if (dw_error == DWORD(CERT_E_UNTRUSTEDROOT)) return "untrusted";
    if (dw_error == DWORD(CERT_E_REVOKED)) return "revoked";
    if (dw_error & CERT_TRUST_IS_REVOKED) return "revoked";
    if (dw_error & CERT_TRUST_IS_NOT_TIME_VALID) return "expired";
    if (dw_error & CERT_TRUST_IS_NOT_TIME_NESTED) return "expired";
    if (dw_error & CERT_TRUST_IS_UNTRUSTED_ROOT) return "untrusted";
    if (dw_error & CERT_TRUST_IS_PARTIAL_CHAIN) return "untrusted";
    return "invalid";
}

inline Outcome outcome_for_cert_class(const std::string& cert_class) {
    if (cert_class == "expired") return Outcome::cert_expired;
    if (cert_class == "wrong_name") return Outcome::cert_wrong_name;
    if (cert_class == "untrusted") return Outcome::cert_untrusted;
    if (cert_class == "revoked") return Outcome::cert_revoked;
    return Outcome::cert_invalid;
}

// ---- Small helpers -------------------------------------------------------

inline bool cancelled(const Options& options) {
    if (options.stop_flag && options.stop_flag->load(std::memory_order_relaxed))
        return true;
    if (options.stop_flag_bool && *options.stop_flag_bool) return true;
    return false;
}

inline bool has_forbidden_chars(const std::string& s) {
    for (unsigned char c : s)
        if (c <= 32 || c == 127 || c == '\0') return true;
    return false;
}

inline std::string lower_ascii(std::string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return s;
}

inline std::string trim_ascii(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

inline bool is_ip_literal(const std::string& s) {
    in_addr v4{};
    if (inet_pton(AF_INET, s.c_str(), &v4) == 1) return true;
    in6_addr v6{};
    return inet_pton(AF_INET6, s.c_str(), &v6) == 1;
}

inline bool valid_header_name(const std::string& name) {
    if (name.empty() || name.size() > 64) return false;
    static const char* token = "!#$%&'*+-.^_`|~";
    for (unsigned char c : name) {
        bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                  (c >= '0' && c <= '9') || std::strchr(token, c) != nullptr;
        if (!ok) return false;
    }
    return true;
}

inline std::wstring wide_from_utf8(const std::string& s) {
    if (s.empty()) return L"";
    int need = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, nullptr, 0);
    if (need <= 1) {
        // Fall back to a widening copy for short/odd inputs.
        std::wstring out;
        for (unsigned char c : s) out.push_back(wchar_t(c));
        return out;
    }
    std::wstring out(static_cast<size_t>(need - 1), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, out.data(), need);
    return out;
}

// Chunked transfer-coding decoder (incremental, bounded). Lines are
// capped at 8 KiB; body growth is capped by the caller at max_body.
struct ChunkedDecoder {
    enum class State { size_line, data, crlf_after_data, trailers, done };
    State state = State::size_line;
    std::string line;
    unsigned long long remaining_in_chunk = 0;
    int crlf_seen = 0;
    bool error = false;

    bool done() const { return state == State::done; }

    // Consumes up to n bytes, appending decoded body bytes. Returns the
    // number consumed. Sets truncated (and stops consuming) when the
    // caller's body cap would be exceeded.
    size_t feed(const char* data, size_t n, std::string& body, size_t cap,
                bool& truncated) {
        size_t used = 0;
        while (used < n && !error && !done()) {
            if (state == State::size_line || state == State::trailers) {
                char c = data[used++];
                if (line.size() >= 8192) { error = true; break; }
                line.push_back(c);
                if (c == '\n') {
                    if (line.size() < 2 || line[line.size() - 2] != '\r') {
                        error = true; break;
                    }
                    std::string text = line.substr(0, line.size() - 2);
                    line.clear();
                    if (state == State::trailers) {
                        if (text.empty()) state = State::done;
                        continue;
                    }
                    size_t semi = text.find(';');
                    std::string hex = trim_ascii(text.substr(0, semi));
                    if (hex.empty() || hex.size() > 16) { error = true; break; }
                    unsigned long long value = 0;
                    bool hex_ok = true;
                    for (char ch : hex) {
                        unsigned digit;
                        if (ch >= '0' && ch <= '9') digit = unsigned(ch - '0');
                        else if (ch >= 'a' && ch <= 'f') digit = unsigned(ch - 'a' + 10);
                        else if (ch >= 'A' && ch <= 'F') digit = unsigned(ch - 'A' + 10);
                        else { hex_ok = false; break; }
                        value = value * 16 + digit;
                    }
                    if (!hex_ok) { error = true; break; }
                    if (value == 0) { state = State::trailers; }
                    else { remaining_in_chunk = value; state = State::data; }
                }
            } else if (state == State::data) {
                size_t avail = n - used;
                unsigned long long take64 =
                    remaining_in_chunk < avail ? remaining_in_chunk : avail;
                size_t take = static_cast<size_t>(take64);
                if (body.size() + take > cap) {
                    size_t room = cap > body.size() ? cap - body.size() : 0;
                    body.append(data + used, room);
                    truncated = true;
                    return used + room;
                }
                body.append(data + used, take);
                used += take;
                remaining_in_chunk -= take;
                if (remaining_in_chunk == 0) { state = State::crlf_after_data; crlf_seen = 0; }
            } else if (state == State::crlf_after_data) {
                char c = data[used++];
                char expect = crlf_seen == 0 ? '\r' : '\n';
                if (c != expect) { error = true; break; }
                if (++crlf_seen == 2) { state = State::size_line; crlf_seen = 0; }
            }
        }
        return used;
    }
};

namespace detail {

struct SocketGuard {
    SOCKET sock = INVALID_SOCKET;
    ~SocketGuard() { if (sock != INVALID_SOCKET) closesocket(sock); }
    SocketGuard() = default;
    SocketGuard(const SocketGuard&) = delete;
    SocketGuard& operator=(const SocketGuard&) = delete;
};

struct WsaGuard {
    bool up = false;
    ~WsaGuard() { if (up) WSACleanup(); }
    WsaGuard() = default;
    WsaGuard(const WsaGuard&) = delete;
    WsaGuard& operator=(const WsaGuard&) = delete;
};

struct CredGuard {
    CredHandle cred{};
    bool held = false;
    ~CredGuard() { if (held) FreeCredentialsHandle(&cred); }
    CredGuard() = default;
    CredGuard(const CredGuard&) = delete;
    CredGuard& operator=(const CredGuard&) = delete;
};

struct CtxtGuard {
    CtxtHandle ctx{};
    bool held = false;
    ~CtxtGuard() { if (held) DeleteSecurityContext(&ctx); }
    CtxtGuard() = default;
    CtxtGuard(const CtxtGuard&) = delete;
    CtxtGuard& operator=(const CtxtGuard&) = delete;
};

inline void set_result(Result& res, Outcome outcome, const char* stage) {
    res.outcome = outcome;
    res.failed_stage = stage;
}

inline bool send_raw(SOCKET sock, const void* data, size_t len,
                      const Options& options, Result& res) {
    const char* p = static_cast<const char*>(data);
    size_t sent = 0;
    while (sent < len) {
        if (cancelled(options)) {
            set_result(res, Outcome::cancelled, "send");
            res.wsa_error = 995; // WSA_OPERATION_ABORTED
            return false;
        }
        int n = send(sock, p + sent,
                     static_cast<int>((len - sent) > 0x40000000 ? 0x40000000 : (len - sent)), 0);
        if (n == SOCKET_ERROR) {
            int err = WSAGetLastError();
            res.wsa_error = err;
            res.win32_error = static_cast<DWORD>(err);
            set_result(res, err == WSAETIMEDOUT ? Outcome::timeout : Outcome::send_failed, "send");
            return false;
        }
        if (n == 0) {
            set_result(res, Outcome::send_failed, "send");
            return false;
        }
        sent += static_cast<size_t>(n);
    }
    return true;
}

// One raw recv, bounded by the recv timeout and polled in short
// slices so the cancel flag is honoured promptly between recv calls
// (SO_RCVTIMEO is also set as a backstop). Returns bytes read (>=0),
// or -1 with res filled.
inline int recv_raw(SOCKET sock, void* buf, size_t len, const Options& options,
                    Result& res, const char* stage) {
    ULONGLONG deadline =
        GetTickCount64() + static_cast<ULONGLONG>(clamp_ms(options.timeouts.recv_ms));
    for (;;) {
        if (cancelled(options)) {
            set_result(res, Outcome::cancelled, stage);
            res.wsa_error = 995; // WSA_OPERATION_ABORTED
            return -1;
        }
        fd_set read_set;
        FD_ZERO(&read_set);
        FD_SET(sock, &read_set);
        timeval tv{0, 50000}; // 50 ms slices
        int sel = select(0, &read_set, nullptr, nullptr, &tv);
        if (sel == SOCKET_ERROR) {
            int err = WSAGetLastError();
            res.wsa_error = err;
            res.win32_error = static_cast<DWORD>(err);
            set_result(res, Outcome::recv_failed, stage);
            return -1;
        }
        if (sel > 0) break;
        if (GetTickCount64() >= deadline) {
            res.wsa_error = WSAETIMEDOUT;
            set_result(res, Outcome::timeout, stage);
            return -1;
        }
    }
    int n = recv(sock, static_cast<char*>(buf), static_cast<int>(len), 0);
    if (n == SOCKET_ERROR) {
        int err = WSAGetLastError();
        res.wsa_error = err;
        res.win32_error = static_cast<DWORD>(err);
        set_result(res, err == WSAETIMEDOUT ? Outcome::timeout : Outcome::recv_failed, stage);
        return -1;
    }
    return n;
}

// Non-blocking connect with a deadline; cancel is polled in slices.
inline bool connect_with_timeout(SOCKET sock, const sockaddr* addr, int addrlen,
                                 const Options& options, Result& res) {
    u_long noblock = 1;
    ioctlsocket(sock, FIONBIO, &noblock);
    int rc = connect(sock, addr, addrlen);
    if (rc == 0) {
        u_long blocking = 0;
        ioctlsocket(sock, FIONBIO, &blocking);
        return true;
    }
    int err = WSAGetLastError();
    if (err != WSAEWOULDBLOCK) {
        res.wsa_error = err;
        res.win32_error = static_cast<DWORD>(err);
        set_result(res, Outcome::connect_failed, "connect");
        return false;
    }
    ULONGLONG deadline =
        GetTickCount64() + static_cast<ULONGLONG>(clamp_ms(options.timeouts.connect_ms));
    while (true) {
        if (cancelled(options)) {
            set_result(res, Outcome::cancelled, "connect");
            return false;
        }
        ULONGLONG now = GetTickCount64();
        if (now >= deadline) {
            set_result(res, Outcome::timeout, "connect");
            res.wsa_error = WSAETIMEDOUT;
            return false;
        }
        DWORD slice = static_cast<DWORD>(now + 50 < deadline ? 50 : (deadline - now));
        fd_set write_set;
        FD_ZERO(&write_set);
        FD_SET(sock, &write_set);
        timeval tv{static_cast<long>(slice / 1000), static_cast<long>((slice % 1000) * 1000)};
        int sel = select(0, nullptr, &write_set, nullptr, &tv);
        if (sel == SOCKET_ERROR) {
            res.wsa_error = WSAGetLastError();
            set_result(res, Outcome::connect_failed, "connect");
            return false;
        }
        if (sel > 0) break;
    }
    int so_err = 0;
    int so_len = sizeof(so_err);
    if (getsockopt(sock, SOL_SOCKET, SO_ERROR, reinterpret_cast<char*>(&so_err), &so_len) != 0 ||
        so_err != 0) {
        res.wsa_error = so_err ? so_err : WSAGetLastError();
        res.win32_error = static_cast<DWORD>(res.wsa_error);
        set_result(res, Outcome::connect_failed, "connect");
        return false;
    }
    u_long blocking = 0;
    ioctlsocket(sock, FIONBIO, &blocking);
    return true;
}

// ---- Explicit extra-root validation (manual mode fallback) -------------
// The Windows chain engine will not anchor a chain at a root that lives
// only in a caller-supplied MEMORY store: CertGetCertificateChain +
// CERT_CHAIN_POLICY_SSL reports CERT_E_UNTRUSTEDROOT for such roots even
// with CERT_CHAIN_ENABLE_PEER_TRUST / ONLY_ADDITIONAL_AND_AUTH_ROOT /
// ALLOW_TESTROOT (verified empirically; see the spike doc). And
// SCH_CRED_RESTRICTED_ROOTS/hRootStore is honoured on the SCHANNEL_CRED
// *server* side only — a client credential ignores it (also verified
// empirically: SEC_E_UNTRUSTED_ROOT). So when the chain-policy pass
// fails specifically as untrusted-root, manual mode falls back to this
// explicit check against the caller's extra store: leaf name (SAN
// dNSName/iPAddress, CN only when no SAN is present), validity window,
// server-auth EKU when an EKU extension is present, and a signature
// chain from the leaf to a byte-identical anchor in the extra store
// (intermediates may also be supplied in that store). This fallback is
// test-root machinery only: production probes use automatic Schannel
// validation. Revocation is not checked on this path.

inline bool der_read_length(const unsigned char*& p, const unsigned char* end,
                            size_t& len) {
    if (p >= end) return false;
    unsigned char b = *p++;
    if (b < 0x80) { len = b; return true; }
    unsigned n = b & 0x7f;
    if (n == 0 || n > 4 || static_cast<size_t>(end - p) < n) return false;
    len = 0;
    for (unsigned i = 0; i < n; ++i) len = (len << 8) | *p++;
    return true;
}

inline std::string oid_to_string(const unsigned char* p, size_t len) {
    if (len == 0) return "";
    std::string out = std::to_string(p[0] / 40) + "." + std::to_string(p[0] % 40);
    unsigned long long v = 0;
    bool in_arc = false;
    for (size_t i = 1; i < len; ++i) {
        v = (v << 7) | (p[i] & 0x7f);
        in_arc = true;
        if (!(p[i] & 0x80)) {
            out += "." + std::to_string(v);
            v = 0;
            in_arc = false;
        }
    }
    return in_arc ? std::string() : out;
}

inline bool cert_name_matches(const PCCERT_CONTEXT cert,
                              const std::string& server_name) {
    std::vector<std::string> dns_names;
    std::vector<std::vector<unsigned char>> ip_names;
    bool have_san = false;
    const CERT_EXTENSION* ext = CertFindExtension(
        "2.5.29.17", cert->pCertInfo->cExtension, cert->pCertInfo->rgExtension);
    if (ext) {
        have_san = true;
        const unsigned char* p = ext->Value.pbData;
        const unsigned char* end = p + ext->Value.cbData;
        size_t len = 0;
        if (p >= end || *p++ != 0x30 || !der_read_length(p, end, len) ||
            static_cast<size_t>(end - p) < len)
            return false;
        end = p + len;
        while (p < end) {
            unsigned char tag = *p++;
            size_t item_len = 0;
            if (!der_read_length(p, end, item_len) ||
                static_cast<size_t>(end - p) < item_len)
                return false;
            if (tag == 0x82) // dNSName IA5String
                dns_names.emplace_back(reinterpret_cast<const char*>(p), item_len);
            else if (tag == 0x87) // iPAddress
                ip_names.emplace_back(p, p + item_len);
            p += item_len;
        }
    }
    if (is_ip_literal(server_name)) {
        unsigned char addr[16];
        size_t want = server_name.find(':') != std::string::npos ? 16 : 4;
        int fam = want == 16 ? AF_INET6 : AF_INET;
        if (inet_pton(fam, server_name.c_str(), addr) != 1) return false;
        for (const auto& ip : ip_names)
            if (ip.size() == want && std::memcmp(ip.data(), addr, want) == 0)
                return true;
        return false;
    }
    std::string wanted = lower_ascii(server_name);
    if (have_san) {
        for (const std::string& candidate : dns_names) {
            std::string name = lower_ascii(candidate);
            if (name == wanted) return true;
            if (name.compare(0, 2, "*.") == 0) {
                std::string suffix = name.substr(1); // ".rest"
                size_t dot = wanted.find('.');
                if (dot != std::string::npos && dot > 0 &&
                    wanted.substr(dot) == suffix)
                    return true;
            }
        }
        return false;
    }
    // No SAN extension: legacy CN comparison.
    char buffer[512];
    DWORD written = CertGetNameStringA(cert, CERT_NAME_SIMPLE_DISPLAY_TYPE, 0,
                                       nullptr, buffer, sizeof(buffer));
    if (written == 0) return false;
    return lower_ascii(buffer) == wanted;
}

inline std::string cert_time_class(const PCCERT_CONTEXT cert) {
    FILETIME now{};
    GetSystemTimeAsFileTime(&now);
    if (CompareFileTime(&now, &cert->pCertInfo->NotBefore) < 0) return "invalid";
    if (CompareFileTime(&now, &cert->pCertInfo->NotAfter) > 0) return "expired";
    return "";
}

inline bool cert_eku_allows_server_auth(const PCCERT_CONTEXT cert) {
    const CERT_EXTENSION* ext = CertFindExtension(
        "2.5.29.37", cert->pCertInfo->cExtension, cert->pCertInfo->rgExtension);
    if (!ext) return true; // no EKU extension: usage unrestricted
    const unsigned char* p = ext->Value.pbData;
    const unsigned char* end = p + ext->Value.cbData;
    size_t len = 0;
    if (p >= end || *p++ != 0x30 || !der_read_length(p, end, len) ||
        static_cast<size_t>(end - p) < len)
        return false;
    end = p + len;
    while (p < end) {
        unsigned char tag = *p++;
        size_t item_len = 0;
        if (!der_read_length(p, end, item_len) ||
            static_cast<size_t>(end - p) < item_len)
            return false;
        if (tag == 0x06) {
            std::string oid = oid_to_string(p, item_len);
            if (oid == "1.3.6.1.5.5.7.3.1" || oid == "2.5.29.37.0") return true;
        }
        p += item_len;
    }
    return false;
}

inline bool validate_against_extra_roots(PCCERT_CONTEXT leaf,
                                         const std::string& server_name,
                                         HCERTSTORE extra_roots, Result& res) {
    auto fail = [&](const char* cls, DWORD bits) {
        res.cert_class = cls;
        res.cert_status_bits = bits;
        set_result(res, outcome_for_cert_class(cls), "manual_cert_validation");
        return false;
    };
    if (!cert_name_matches(leaf, server_name))
        return fail("wrong_name", DWORD(CERT_E_CN_NO_MATCH));
    {
        std::string cls = cert_time_class(leaf);
        if (!cls.empty())
            return fail(cls.c_str(),
                        cls == "expired" ? DWORD(CERT_E_EXPIRED) : DWORD(E_INVALIDARG));
    }
    if (!cert_eku_allows_server_auth(leaf))
        return fail("invalid", DWORD(E_INVALIDARG));

    // Store-owned contexts: valid for the caller's store lifetime;
    // never freed here.
    std::vector<PCCERT_CONTEXT> roots;
    for (PCCERT_CONTEXT c = CertEnumCertificatesInStore(extra_roots, nullptr); c;
         c = CertEnumCertificatesInStore(extra_roots, c))
        roots.push_back(c);
    if (roots.empty()) return fail("untrusted", DWORD(CERT_E_UNTRUSTEDROOT));

    PCCERT_CONTEXT current = leaf;
    for (int depth = 0; depth < 8; ++depth) {
        for (PCCERT_CONTEXT root : roots) {
            if (CertCompareCertificate(X509_ASN_ENCODING, current->pCertInfo,
                                       root->pCertInfo))
                return true; // anchored byte-identically in the store
        }
        PCCERT_CONTEXT issuer = nullptr;
        for (PCCERT_CONTEXT candidate : roots) {
            if (CertCompareCertificateName(
                    X509_ASN_ENCODING, &current->pCertInfo->Issuer,
                    &candidate->pCertInfo->Subject)) {
                issuer = candidate;
                break;
            }
        }
        if (!issuer) return fail("untrusted", DWORD(CERT_E_UNTRUSTEDROOT));
        BOOL sig_ok = CryptVerifyCertificateSignature(
            0, X509_ASN_ENCODING, current->pbCertEncoded, current->cbCertEncoded,
            &issuer->pCertInfo->SubjectPublicKeyInfo);
        if (!sig_ok) {
            res.win32_error = GetLastError();
            return fail("invalid", res.win32_error);
        }
        std::string cls = cert_time_class(issuer);
        if (!cls.empty())
            return fail(cls.c_str(),
                        cls == "expired" ? DWORD(CERT_E_EXPIRED) : DWORD(E_INVALIDARG));
        current = issuer;
    }
    return fail("invalid", DWORD(E_INVALIDARG));
}

// Manual (extra-root) certificate validation. Runs inside the handshake
// completion, before any application data is sent.
inline bool validate_remote_cert_manual(CtxtHandle& ctx,
                                        const std::string& server_name,
                                        HCERTSTORE extra_roots, Result& res) {
    PCCERT_CONTEXT cert = nullptr;
    SECURITY_STATUS sc = QueryContextAttributesW(
        &ctx, SECPKG_ATTR_REMOTE_CERT_CONTEXT, &cert);
    if (sc != SEC_E_OK || !cert) {
        res.sc_error = sc;
        res.cert_class = "invalid";
        res.cert_status_bits = static_cast<DWORD>(sc);
        set_result(res, Outcome::cert_invalid, "manual_cert_validation");
        return false;
    }
    std::wstring wide_name = wide_from_utf8(server_name);
    char* server_auth_oid = const_cast<char*>("1.3.6.1.5.5.7.3.1"); // szOID_PKIX_KP_SERVER_AUTH

    SSL_EXTRA_CERT_CHAIN_POLICY_PARA ssl_para{};
    ssl_para.cbSize = sizeof(ssl_para);
    ssl_para.dwAuthType = AUTHTYPE_SERVER;
    ssl_para.fdwChecks = 0;
    ssl_para.pwszServerName = const_cast<LPWSTR>(wide_name.c_str());

    CERT_CHAIN_POLICY_PARA policy_para{};
    policy_para.cbSize = sizeof(policy_para);
    // ALLOW_TESTROOT permits a root present only in the caller's
    // additional (here: memory) store to act as a test root for the
    // SSL policy name/date checks; system roots remain accepted too.
    policy_para.dwFlags = CERT_CHAIN_POLICY_ALLOW_TESTROOT_FLAG;
    policy_para.pvExtraPolicyPara = &ssl_para;

    CERT_CHAIN_PARA para{};
    para.cbSize = sizeof(para);
    para.RequestedUsage.dwType = USAGE_MATCH_TYPE_AND;
    para.RequestedUsage.Usage.cUsageIdentifier = 1;
    para.RequestedUsage.Usage.rgpszUsageIdentifier = &server_auth_oid;

    PCCERT_CHAIN_CONTEXT chain = nullptr;
    // ENABLE_PEER_TRUST lets roots supplied via the additional store
    // (the caller's memory store) anchor the chain; without it the
    // chain engine only trusts system roots and reports
    // CERT_E_UNTRUSTEDROOT for a memory-store-only root.
    DWORD flags = CERT_CHAIN_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT |
                  CERT_CHAIN_ENABLE_PEER_TRUST |
                  CERT_CHAIN_ONLY_ADDITIONAL_AND_AUTH_ROOT;
    BOOL built = CertGetCertificateChain(nullptr, cert, nullptr, extra_roots,
                                         &para, flags, nullptr, &chain);
    DWORD chain_error = built ? DWORD(ERROR_SUCCESS) : GetLastError();
    DWORD policy_error = chain_error;
    if (built && chain) {
        CERT_CHAIN_POLICY_STATUS policy{};
        policy.cbSize = sizeof(policy);
        BOOL pok = CertVerifyCertificateChainPolicy(CERT_CHAIN_POLICY_SSL,
                                                    chain, &policy_para, &policy);
        policy_error = pok ? policy.dwError
                           : (policy.dwError ? policy.dwError : GetLastError());
        if (policy_error == ERROR_SUCCESS && chain->TrustStatus.dwErrorStatus)
            policy_error = chain->TrustStatus.dwErrorStatus;
    }
    if (chain) CertFreeCertificateChain(chain);

    if (built && policy_error == ERROR_SUCCESS) {
        CertFreeCertificateContext(cert);
        return true;
    }
    // Memory-store-only roots fail the chain policy as
    // CERT_E_UNTRUSTEDROOT no matter the chain flags (empirical, see
    // validate_against_extra_roots). Only that class falls through to
    // the explicit extra-store check; wrong-name/expired/etc. policy
    // errors are reported directly.
    {
        std::string cls = cert_class_from_chain_error(policy_error);
        bool untrusted_root =
            cls == "untrusted" &&
            (policy_error == DWORD(CERT_E_UNTRUSTEDROOT) ||
             (policy_error & CERT_TRUST_IS_UNTRUSTED_ROOT) ||
             (policy_error & CERT_TRUST_IS_PARTIAL_CHAIN));
        if (untrusted_root) {
            bool ok = validate_against_extra_roots(cert, server_name,
                                                   extra_roots, res);
            CertFreeCertificateContext(cert);
            return ok;
        }
    }
    CertFreeCertificateContext(cert);
    {
        std::string cls = cert_class_from_chain_error(policy_error);
        if (cls.empty()) cls = "invalid";
        res.cert_class = cls;
        res.cert_status_bits = policy_error;
        if (!built) res.win32_error = chain_error;
        set_result(res, outcome_for_cert_class(cls), "manual_cert_validation");
        return false;
    }
}

inline std::string build_request(const std::string& path,
                                 const std::string& authority,
                                 const std::map<std::string, std::string>& headers) {
    std::string req = "GET " + path + " HTTP/1.1\r\nHost: " + authority + "\r\n";
    bool have_encoding = false;
    for (const auto& [name, value] : headers) {
        if (lower_ascii(name) == "accept-encoding") have_encoding = true;
        req += name + ": " + value + "\r\n";
    }
    if (!have_encoding) req += "Accept-Encoding: identity\r\n";
    req += "Connection: close\r\n\r\n";
    return req;
}

inline bool parse_status_and_headers(const std::string& block, Result& res) {
    size_t line_end = block.find("\r\n");
    if (line_end == std::string::npos) return false;
    std::string status_line = block.substr(0, line_end);
    // "HTTP/1.1 200 OK"
    size_t sp1 = status_line.find(' ');
    if (status_line.compare(0, 5, "HTTP/") != 0 || sp1 == std::string::npos)
        return false;
    size_t sp2 = status_line.find(' ', sp1 + 1);
    std::string code = status_line.substr(
        sp1 + 1, (sp2 == std::string::npos ? status_line.size() : sp2) - sp1 - 1);
    if (code.size() != 3) return false;
    unsigned value = 0;
    for (char c : code) {
        if (c < '0' || c > '9') return false;
        value = value * 10 + unsigned(c - '0');
    }
    res.http_status = value;
    size_t pos = line_end + 2;
    while (pos < block.size()) {
        size_t eol = block.find("\r\n", pos);
        if (eol == std::string::npos) return false;
        if (eol == pos) break; // blank line: end of headers
        std::string line = block.substr(pos, eol - pos);
        size_t colon = line.find(':');
        if (colon == std::string::npos || colon == 0) return false;
        std::string name = lower_ascii(trim_ascii(line.substr(0, colon)));
        std::string value = trim_ascii(line.substr(colon + 1));
        if (!valid_header_name(name)) return false;
        auto inserted = res.headers.emplace(name, value);
        if (!inserted.second &&
            (name == "content-length" || name == "transfer-encoding" ||
             name == "content-range" || name == "etag" ||
             name == "last-modified" || name == "location" ||
             name == "content-encoding"))
            return false; // ambiguous framing, validator or redirect
        pos = eol + 2;
    }
    return true;
}

// ---- Schannel connection state -------------------------------------------

struct TlsConnection {
    CtxtGuard ctx;
    CredGuard cred;
    SecPkgContext_StreamSizes sizes{};
    std::vector<unsigned char> pending; // ciphertext awaiting decryption
    bool handshake_done = false;
};

inline bool tls_handshake(SOCKET sock, TlsConnection& tls,
                          const std::string& server_name,
                          const Options& options, Result& res) {
    // ANSI SSPI entry points are used for the target/package names
    // (both ASCII here); validated as ASCII in pinned_get().
    std::vector<unsigned char> inbuf;
    std::vector<unsigned char> outbuf(32 * 1024);

    const DWORD isc_flags = ISC_REQ_STREAM | ISC_REQ_CONFIDENTIALITY |
                            ISC_REQ_INTEGRITY | ISC_REQ_SEQUENCE_DETECT |
                            (options.extra_root_store
                                 ? DWORD(ISC_REQ_MANUAL_CRED_VALIDATION)
                                 : 0);

    for (int round = 0; round < 64; ++round) {
        if (cancelled(options)) {
            set_result(res, Outcome::cancelled, "handshake");
            return false;
        }
        // Hand Schannel only whole TLS records: a call spanning a partial
        // record leaves the SSPI state machine mid-message and the next call
        // (with a fresh buffer) fails with SEC_E_INVALID_PARAMETER. The
        // record framing (type, version, uint16 length) is read here; the
        // handshake itself is still entirely Schannel's.
        std::size_t usable = 0;
        while (inbuf.size() - usable >= 5) {
            const std::size_t record_len =
                (std::size_t(inbuf[usable + 3]) << 8) | inbuf[usable + 4];
            if (inbuf.size() - usable - 5 < record_len) break;
            usable += 5 + record_len;
        }
        if (usable == 0 && (tls.ctx.held || !inbuf.empty())) {
            // Need more bytes before Schannel can make progress.
            unsigned char chunk[16384];
            int n = recv_raw(sock, chunk, sizeof(chunk), options, res, "handshake");
            if (n < 0) {
                if (res.outcome == Outcome::recv_failed)
                    res.outcome = Outcome::tls_handshake_failed;
                return false;
            }
            if (n == 0) {
                set_result(res, Outcome::tls_handshake_failed, "handshake");
                res.sc_error = SEC_E_ILLEGAL_MESSAGE;
                return false;
            }
            inbuf.insert(inbuf.end(), chunk, chunk + n);
            if (inbuf.size() > 256 * 1024) {
                set_result(res, Outcome::tls_handshake_failed, "handshake");
                return false;
            }
            continue;
        }
        SecBuffer in_buffers[2] = {};
        SecBufferDesc in_desc{0, 0, nullptr};
        if (usable > 0) {
            in_buffers[0] = {static_cast<unsigned long>(usable),
                             SECBUFFER_TOKEN, inbuf.data()};
            in_buffers[1] = {0, SECBUFFER_EMPTY, nullptr};
            in_desc = {SECBUFFER_VERSION, 2, in_buffers};
        }
        SecBuffer out_buffer{static_cast<unsigned long>(outbuf.size()),
                             SECBUFFER_TOKEN, outbuf.data()};
        SecBufferDesc out_desc{SECBUFFER_VERSION, 1, &out_buffer};
        ULONG attrs = 0;
        TimeStamp expiry{};
        SECURITY_STATUS sc = InitializeSecurityContextA(
            &tls.cred.cred, tls.ctx.held ? &tls.ctx.ctx : nullptr,
            const_cast<char*>(server_name.c_str()), isc_flags, 0, SECURITY_NETWORK_DREP,
            usable == 0 ? nullptr : &in_desc, 0,
            &tls.ctx.ctx, &out_desc, &attrs, &expiry);
        tls.ctx.held = true;
        res.sc_error = sc;

        // SEC_I_INCOMPLETE_CREDENTIALS: the server requested a client
        // certificate and none is configured. Retry with the same input;
        // Schannel continues with an empty certificate. The output
        // descriptor still holds its untouched capacity here, so nothing
        // may be sent for this status (doing so corrupts the handshake).
        if (sc == SEC_I_INCOMPLETE_CREDENTIALS) continue;

        // Only a real token may be sent: the descriptor is caller-owned and
        // still carries its capacity when Schannel produced nothing.
        if (out_buffer.BufferType == SECBUFFER_TOKEN &&
            out_buffer.cbBuffer > 0 && out_buffer.pvBuffer) {
            if (!send_raw(sock, out_buffer.pvBuffer, out_buffer.cbBuffer,
                          options, res)) {
                res.failed_stage = "handshake";
                if (res.outcome == Outcome::send_failed) res.outcome = Outcome::tls_handshake_failed;
                return false;
            }
        }

        if (sc == SEC_E_OK) {
            tls.handshake_done = true;
            if (options.request_alpn_http11 && res.alpn_negotiated.empty())
                res.alpn_negotiated = "http/1.1";
            if (options.extra_root_store) {
                if (!validate_remote_cert_manual(tls.ctx.ctx, server_name,
                                                 options.extra_root_store, res)) {
                    return false;
                }
            }
            // Bytes Schannel did not consume (the EXTRA tail of the
            // submitted records) plus any complete-record prefix held back
            // above are post-handshake data for the stream reader.
            std::vector<unsigned char> leftover;
            if (!inbuf.empty()) {
                std::size_t keep = 0;
                if (in_buffers[1].BufferType == SECBUFFER_EXTRA)
                    keep = in_buffers[1].cbBuffer;
                if (keep > usable) keep = usable;
                leftover.assign(inbuf.begin() + (usable - keep), inbuf.end());
            }
            tls.pending = leftover;
            return true;
        }
        bool need_more = (sc == SEC_I_CONTINUE_NEEDED ||
                          sc == SEC_E_INCOMPLETE_MESSAGE ||
                          sc == SEC_I_INCOMPLETE_CREDENTIALS);
        if (!need_more) {
            res.sc_error = sc;
            res.win32_error = GetLastError();
            std::string cls = cert_class_from_schannel_status(sc);
            if (!cls.empty()) {
                res.cert_class = cls;
                res.cert_status_bits = static_cast<DWORD>(sc);
                set_result(res, outcome_for_cert_class(cls), "handshake");
            } else {
                set_result(res, Outcome::tls_handshake_failed, "handshake");
            }
            return false;
        }
        // Consume the input Schannel processed. SECBUFFER_EXTRA is the
        // unconsumed tail of the submitted records (pvBuffer is unreliable:
        // Schannel is observed to leave it NULL, so the length is
        // authoritative, as in libcurl's Schannel backend).
        // SECBUFFER_MISSING means nothing was consumed and the input must be
        // resubmitted unchanged with more bytes appended. Bytes beyond the
        // complete-record prefix are never dropped.
        std::size_t keep = 0;
        if (!inbuf.empty()) {
            if (in_buffers[1].BufferType == SECBUFFER_EXTRA)
                keep = in_buffers[1].cbBuffer;
            else if (in_buffers[1].BufferType == SECBUFFER_MISSING)
                keep = usable;
            if (keep > usable) keep = usable;
        }
        inbuf.erase(inbuf.begin(), inbuf.begin() + (usable - keep));
        {
            unsigned char chunk[16384];
            int n = recv_raw(sock, chunk, sizeof(chunk), options, res, "handshake");
            if (n < 0) {
                if (res.outcome == Outcome::recv_failed)
                    res.outcome = Outcome::tls_handshake_failed;
                return false;
            }
            if (n == 0) {
                set_result(res, Outcome::tls_handshake_failed, "handshake");
                res.sc_error = SEC_E_ILLEGAL_MESSAGE;
                return false;
            }
            inbuf.insert(inbuf.end(), chunk, chunk + n);
            if (inbuf.size() > 256 * 1024) {
                set_result(res, Outcome::tls_handshake_failed, "handshake");
                return false;
            }
        }
    }
    set_result(res, Outcome::tls_handshake_failed, "handshake");
    return false;
}

inline bool tls_send_all(SOCKET sock, TlsConnection& tls, const std::string& data,
                         const Options& options, Result& res) {
    size_t max_piece = tls.sizes.cbMaximumMessage ? tls.sizes.cbMaximumMessage : 16384;
    size_t pos = 0;
    while (pos < data.size()) {
        if (cancelled(options)) {
            set_result(res, Outcome::cancelled, "send");
            return false;
        }
        size_t piece = data.size() - pos;
        if (piece > max_piece) piece = max_piece;
        std::vector<unsigned char> token(tls.sizes.cbHeader + 16);
        std::vector<unsigned char> plain(data.data() + pos,
                                         data.data() + pos + piece);
        if (plain.size() < max_piece) plain.resize(max_piece);
        std::vector<unsigned char> trailer(tls.sizes.cbTrailer + 16);
        SecBuffer buffers[4] = {};
        buffers[0] = {tls.sizes.cbHeader, SECBUFFER_TOKEN, token.data()};
        buffers[1] = {static_cast<unsigned long>(piece), SECBUFFER_DATA,
                      plain.data()};
        buffers[2] = {tls.sizes.cbTrailer, SECBUFFER_STREAM_TRAILER, trailer.data()};
        buffers[3] = {0, SECBUFFER_EMPTY, nullptr};
        SecBufferDesc desc{SECBUFFER_VERSION, 4, buffers};
        SECURITY_STATUS sc = EncryptMessage(&tls.ctx.ctx, 0, &desc, 0);
        if (sc != SEC_E_OK) {
            res.sc_error = sc;
            set_result(res, Outcome::send_failed, "send");
            return false;
        }
        if (buffers[0].cbBuffer &&
            !send_raw(sock, buffers[0].pvBuffer ? buffers[0].pvBuffer : token.data(),
                      buffers[0].cbBuffer, options, res))
            return false;
        if (buffers[1].cbBuffer &&
            !send_raw(sock, buffers[1].pvBuffer ? buffers[1].pvBuffer : plain.data(),
                      buffers[1].cbBuffer, options, res))
            return false;
        if (buffers[2].cbBuffer &&
            !send_raw(sock, buffers[2].pvBuffer ? buffers[2].pvBuffer : trailer.data(),
                      buffers[2].cbBuffer, options, res))
            return false;
        pos += piece;
    }
    return true;
}

// Fills `chunk` with the next decrypted plaintext piece. Returns false
// with res set on failure; sets chunk empty at clean EOF.
inline bool tls_read_chunk(SOCKET sock, TlsConnection& tls, std::string& chunk,
                           const Options& options, Result& res) {
    chunk.clear();
    for (;;) {
        if (tls.pending.empty()) {
            unsigned char buf[16384];
            int n = recv_raw(sock, buf, sizeof(buf), options, res, "recv");
            if (n < 0) return false;
            if (n == 0) return true; // EOF, chunk empty
            tls.pending.insert(tls.pending.end(), buf, buf + n);
            continue;
        }
        // DecryptMessage buffer arrangement (empirical, matches
        // libcurl's schannel backend): input is
        // [DATA(pending), EMPTY, EMPTY, EMPTY] in an oversized work
        // buffer; on SEC_E_OK the plaintext is returned in buffer[1]
        // (re-typed SECBUFFER_DATA), buffer[0] becomes the stream
        // header and buffer[2] the trailer, and unconsumed ciphertext
        // (if any) is reported as SECBUFFER_EXTRA in a later buffer.
        // The textbook [DATA, EMPTY, TOKEN, MISSING] arrangement
        // returns SEC_E_INVALID_TOKEN on this Windows build.
        std::vector<unsigned char> work(tls.pending.size() +
                                        tls.sizes.cbHeader + tls.sizes.cbTrailer +
                                        tls.sizes.cbMaximumMessage + 64);
        std::memcpy(work.data(), tls.pending.data(), tls.pending.size());
        SecBuffer buffers[4] = {};
        buffers[0] = {static_cast<unsigned long>(tls.pending.size()),
                      SECBUFFER_DATA, work.data()};
        buffers[1] = {0, SECBUFFER_EMPTY, nullptr};
        buffers[2] = {0, SECBUFFER_EMPTY, nullptr};
        buffers[3] = {0, SECBUFFER_EMPTY, nullptr};
        SecBufferDesc desc{SECBUFFER_VERSION, 4, buffers};
        SECURITY_STATUS sc = DecryptMessage(&tls.ctx.ctx, &desc, 0, nullptr);
        if (std::getenv("PINNED_PROBE_DEBUG")) {
            std::fprintf(stderr,
                         "[pinned_probe] decrypt pending=%zu sc=0x%08lx "
                         "b0.cb=%lu b1.cb=%lu b2.cb=%lu b3.cb=%lu "
                         "head=%02x %02x %02x %02x %02x\n",
                         tls.pending.size(), (unsigned long)sc,
                         buffers[0].cbBuffer, buffers[1].cbBuffer,
                         buffers[2].cbBuffer, buffers[3].cbBuffer,
                         tls.pending.size() > 0 ? tls.pending[0] : 0,
                         tls.pending.size() > 1 ? tls.pending[1] : 0,
                         tls.pending.size() > 2 ? tls.pending[2] : 0,
                         tls.pending.size() > 3 ? tls.pending[3] : 0,
                         tls.pending.size() > 4 ? tls.pending[4] : 0);
        }
        if (sc == SEC_E_INCOMPLETE_MESSAGE) {
            unsigned char buf[16384];
            int n = recv_raw(sock, buf, sizeof(buf), options, res, "recv");
            if (n < 0) return false;
            if (n == 0) {
                set_result(res, Outcome::malformed_response, "recv");
                return false;
            }
            tls.pending.insert(tls.pending.end(), buf, buf + n);
            if (tls.pending.size() > 256 * 1024) {
                set_result(res, Outcome::malformed_response, "recv");
                return false;
            }
            continue;
        }
        if (sc != SEC_E_OK) {
            res.sc_error = sc;
            std::string cls = cert_class_from_schannel_status(sc);
            if (!cls.empty()) {
                res.cert_class = cls;
                res.cert_status_bits = static_cast<DWORD>(sc);
                set_result(res, outcome_for_cert_class(cls), "recv");
            } else {
                set_result(res, Outcome::recv_failed, "recv");
            }
            return false;
        }
        // Plaintext is the buffer re-typed SECBUFFER_DATA (buffer[1]
        // in the curl arrangement; buffer[0] on older arrangements).
        const SecBuffer* data_buffer = nullptr;
        for (const SecBuffer& b : buffers) {
            if (b.BufferType == SECBUFFER_DATA) { data_buffer = &b; break; }
        }
        std::string plain;
        if (data_buffer && data_buffer->pvBuffer && data_buffer->cbBuffer > 0)
            plain.assign(reinterpret_cast<const char*>(data_buffer->pvBuffer),
                         data_buffer->cbBuffer);
        std::vector<unsigned char> leftover;
        for (const SecBuffer& b : buffers) {
            if (b.BufferType == SECBUFFER_EXTRA && b.cbBuffer > 0 && b.pvBuffer) {
                const unsigned char* left =
                    static_cast<const unsigned char*>(b.pvBuffer);
                leftover.assign(left, left + b.cbBuffer);
                break;
            }
        }
        tls.pending = leftover;
        chunk = plain;
        return true;
    }
}

inline bool acquire_client_cred(TlsConnection& tls, const Options& options,
                                Result& res) {
    SECURITY_STATUS sc;
    if (options.request_alpn_http11) {
        // SCH_CREDENTIALS (version 5) with one TLS_PARAMETERS entry
        // offering only "http/1.1". Availability is build-dependent;
        // failure here is a hard failure (no silent downgrade).
        static wchar_t alpn_id[] = L"http/1.1";
        UNICODE_STRING alpn{16, 16, alpn_id};
        TLS_PARAMETERS params{};
        params.cAlpnIds = 1;
        params.rgstrAlpnIds = &alpn;
        params.grbitDisabledProtocols =
            SP_PROT_TLS1_0_CLIENT | SP_PROT_TLS1_1_CLIENT | SP_PROT_SSL3_CLIENT |
            SP_PROT_TLS1_3_CLIENT;
        params.dwFlags = 0;
        SCH_CREDENTIALS creds{};
        creds.dwVersion = SCH_CREDENTIALS_VERSION;
        creds.dwCredFormat = SCH_CRED_FORMAT_CERT_CONTEXT;
        creds.cTlsParameters = 1;
        creds.pTlsParameters = &params;
        creds.dwFlags = SCH_USE_STRONG_CRYPTO | SCH_CRED_IGNORE_NO_REVOCATION_CHECK |
                        SCH_CRED_IGNORE_REVOCATION_OFFLINE;
        if (options.extra_root_store) {
            creds.hRootStore = options.extra_root_store;
            creds.dwFlags |= SCH_CRED_MANUAL_CRED_VALIDATION;
        }
        res.alpn_offered = "http/1.1";
        sc = AcquireCredentialsHandleA(nullptr, UNISP_NAME_A, SECPKG_CRED_OUTBOUND,
                                       nullptr, &creds, nullptr, nullptr,
                                       &tls.cred.cred, nullptr);
    } else {
        SCHANNEL_CRED creds{};
        creds.dwVersion = SCHANNEL_CRED_VERSION;
        creds.grbitEnabledProtocols = SP_PROT_TLS1_2_CLIENT;
        creds.dwFlags = SCH_USE_STRONG_CRYPTO | SCH_CRED_IGNORE_NO_REVOCATION_CHECK |
                        SCH_CRED_IGNORE_REVOCATION_OFFLINE;
        if (options.extra_root_store) {
            creds.hRootStore = options.extra_root_store;
            creds.dwFlags |= SCH_CRED_MANUAL_CRED_VALIDATION;
        }
        sc = AcquireCredentialsHandleA(nullptr, UNISP_NAME_A, SECPKG_CRED_OUTBOUND,
                                       nullptr, &creds, nullptr, nullptr,
                                       &tls.cred.cred, nullptr);
    }
    if (sc != SEC_E_OK) {
        res.sc_error = sc;
        res.win32_error = GetLastError();
        set_result(res, Outcome::tls_handshake_failed, "acquire_credentials");
        return false;
    }
    tls.cred.held = true;
    return true;
}

// Shared HTTP/1.1 response reader for an already connected (optionally TLS)
// socket. The caller supplies diagnostics in `res` (connect_ip/server_name/
// proxy_endpoint) and owns the socket. This is the exact loop the direct
// transport has always used; the proxied transport reuses it unchanged so
// framing, caps, callbacks and cancellation behave identically.
inline Result read_response(SOCKET sock, bool https, TlsConnection& tls,
                            const Options& options, Result res) {
    // Read and parse the response incrementally.
    std::string buffer;          // plaintext not yet consumed by the parser
    bool headers_done = false;
    enum class BodyMode { unknown, none, length, chunked, close_delimited };
    BodyMode mode = BodyMode::unknown;
    unsigned long long length_remaining = 0;
    size_t body_total = 0;
    ChunkedDecoder decoder;
    auto deliver = [&](const char* bytes, size_t size) {
        if (size > options.max_body_bytes - body_total) {
            res.truncated = true;
            set_result(res, Outcome::response_too_large, "parse");
            return false;
        }
        if (options.on_body) {
            if (!options.on_body(bytes, size)) {
                set_result(res, Outcome::callback_failed, "sink");
                return false;
            }
        } else {
            res.body.append(bytes, size);
        }
        body_total += size;
        return true;
    };

    auto body_complete = [&]() {
        if (!headers_done) return false;
        switch (mode) {
            case BodyMode::none: return true;
            case BodyMode::length: return length_remaining == 0;
            case BodyMode::chunked: return decoder.done();
            default: return false;
        }
    };

    for (;;) {
        if (body_complete()) break;
        if (cancelled(options)) {
            set_result(res, Outcome::cancelled, "recv");
            return res;
        }
        std::string chunk;
        bool eof = false;
        if (https) {
            if (!tls_read_chunk(sock, tls, chunk, options, res))
                return res;
            eof = chunk.empty();
        } else {
            char buf[16384];
            int n = recv_raw(sock, buf, sizeof(buf), options, res, "recv");
            if (n < 0) return res;
            if (n == 0) eof = true;
            else chunk.assign(buf, buf + n);
        }

        if (!chunk.empty()) buffer += chunk;

        if (!headers_done) {
            size_t end = buffer.find("\r\n\r\n");
            if (end == std::string::npos) {
                if (buffer.size() > options.max_header_bytes) {
                    res.truncated = true;
                    set_result(res, Outcome::response_too_large, "parse");
                    return res;
                }
                if (eof) {
                    set_result(res, Outcome::malformed_response, "parse");
                    return res;
                }
                continue;
            }
            if (end + 4 > options.max_header_bytes) {
                res.truncated = true;
                set_result(res, Outcome::response_too_large, "parse");
                return res;
            }
            std::string block = buffer.substr(0, end + 2); // incl. final CRLF
            if (!parse_status_and_headers(block + "\r\n", res)) {
                set_result(res, Outcome::malformed_response, "parse");
                return res;
            }
            buffer.erase(0, end + 4);
            headers_done = true;

            unsigned status = res.http_status;
            if ((status >= 100 && status < 200) || status == 204 || status == 304) {
                mode = BodyMode::none;
            } else {
                auto te = res.headers.find("transfer-encoding");
                auto cl = res.headers.find("content-length");
                if (te != res.headers.end() &&
                    (cl != res.headers.end() ||
                     lower_ascii(trim_ascii(te->second)) != "chunked")) {
                    set_result(res, Outcome::malformed_response, "parse");
                    return res;
                }
                if (te != res.headers.end() &&
                    lower_ascii(te->second).find("chunked") !=
                        std::string::npos) {
                    mode = BodyMode::chunked;
                } else if (cl != res.headers.end()) {
                    std::string v = trim_ascii(cl->second);
                    unsigned long long value = 0;
                    bool digits = !v.empty();
                    for (char c : v) {
                        if (c < '0' || c > '9') { digits = false; break; }
                        value = value * 10 + unsigned(c - '0');
                        if (value > (1ULL << 62)) { digits = false; break; }
                    }
                    if (!digits) {
                        set_result(res, Outcome::malformed_response, "parse");
                        return res;
                    }
                    length_remaining = value;
                    mode = BodyMode::length;
                    if (value > options.max_body_bytes - body_total) {
                        // Still drain nothing: the declared body alone
                        // exceeds the probe cap.
                        res.truncated = true;
                        set_result(res, Outcome::response_too_large, "parse");
                        return res;
                    }
                } else {
                    mode = BodyMode::close_delimited;
                }
            }
            if (options.on_headers &&
                !options.on_headers(res.http_status, res.headers)) {
                set_result(res, Outcome::callback_failed, "headers");
                return res;
            }
            if (body_complete()) break;
        }

        // Consume body bytes from buffer.
        if (headers_done && !buffer.empty() && mode != BodyMode::none) {
            if (mode == BodyMode::length) {
                size_t take = buffer.size();
                if (take > length_remaining) take = static_cast<size_t>(length_remaining);
                if (!deliver(buffer.data(), take)) return res;
                buffer.erase(0, take);
                length_remaining -= take;
            } else if (mode == BodyMode::chunked) {
                bool truncated = false;
                std::string decoded;
                size_t used = decoder.feed(
                    buffer.data(), buffer.size(), decoded,
                    options.on_body ? buffer.size() : options.max_body_bytes - body_total,
                    truncated);
                buffer.erase(0, used);
                if (decoder.error) {
                    set_result(res, Outcome::malformed_response, "parse");
                    return res;
                }
                if (truncated || decoded.size() >
                        options.max_body_bytes - body_total) {
                    res.truncated = true;
                    set_result(res, Outcome::response_too_large, "parse");
                    return res;
                }
                if (!decoded.empty() && !deliver(decoded.data(), decoded.size()))
                    return res;
            } else if (mode == BodyMode::close_delimited) {
                if (!deliver(buffer.data(), buffer.size())) return res;
                buffer.clear();
            }
        }

        if (eof) {
            if (mode == BodyMode::close_delimited && headers_done) {
                res.response_complete = true;
                set_result(res, Outcome::ok, "parse");
                res.failed_stage.clear();
                return res;
            }
            if (body_complete()) break;
            // EOF mid-headers or mid-body (length/chunked): malformed.
            set_result(res, Outcome::malformed_response, "parse");
            return res;
        }
    }

    res.response_complete = true;
    set_result(res, Outcome::ok, "parse");
    res.failed_stage.clear();
    return res;
}

} // namespace detail

// ---- Core request ---------------------------------------------------------
// https selects the Schannel path; http is the Option-2 proven path
// (dial the IP literal, present the authority in Host). Both share the
// request/response plumbing below. `server_name` is required (and
// non-empty) for https and ignored for http.

inline Result pinned_get(bool https, const std::string& connect_ip,
                         const std::string& server_name,
                         const std::string& authority, unsigned port,
                         const std::string& path,
                         const std::map<std::string, std::string>& headers,
                         const Options& options) {
    Result res;
    res.connect_ip = connect_ip;
    res.server_name = server_name;

    // Validation first: refuse before touching the network.
    if (options.use_proxy) {
        detail::set_result(res, Outcome::refused_proxy, "validate");
        return res;
    }
    if (connect_ip.empty() || !is_ip_literal(connect_ip)) {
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
        // The SSPI target name is passed via the ANSI entry point, so
        // the TLS server name must be printable ASCII (DNS name or IP
        // literal — IDNA/punycode resolution is the caller's job,
        // exactly as in capture_parity::parse_url).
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
    if (path.empty() || path[0] != '/' || path.find('#') != std::string::npos ||
        has_forbidden_chars(path)) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    for (const auto& [name, value] : headers) {
        std::string lname = lower_ascii(name);
        if (!valid_header_name(name) || value.size() > 8192 ||
            value.find_first_of("\r\n") != std::string::npos ||
            value.find('\0') != std::string::npos ||
            lname == "host" || lname == "content-length" ||
            lname == "transfer-encoding" || lname == "connection") {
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

    // Build the sockaddr from the literal ONLY (inet_pton, no DNS).
    detail::SocketGuard sock_guard;
    sockaddr_storage storage{};
    int addrlen = 0;
    if (connect_ip.find(':') != std::string::npos) {
        auto* in6 = reinterpret_cast<sockaddr_in6*>(&storage);
        in6->sin6_family = AF_INET6;
        in6->sin6_port = htons(static_cast<u_short>(port));
        if (inet_pton(AF_INET6, connect_ip.c_str(), &in6->sin6_addr) != 1) {
            detail::set_result(res, Outcome::invalid_argument, "validate");
            return res;
        }
        addrlen = sizeof(sockaddr_in6);
    } else {
        auto* in4 = reinterpret_cast<sockaddr_in*>(&storage);
        in4->sin_family = AF_INET;
        in4->sin_port = htons(static_cast<u_short>(port));
        if (inet_pton(AF_INET, connect_ip.c_str(), &in4->sin_addr) != 1) {
            detail::set_result(res, Outcome::invalid_argument, "validate");
            return res;
        }
        addrlen = sizeof(sockaddr_in);
    }

    sock_guard.sock = socket(storage.ss_family, SOCK_STREAM, IPPROTO_TCP);
    if (sock_guard.sock == INVALID_SOCKET) {
        res.wsa_error = WSAGetLastError();
        detail::set_result(res, Outcome::connect_failed, "connect");
        return res;
    }
    DWORD timeout_ms = static_cast<DWORD>(clamp_ms(options.timeouts.recv_ms));
    setsockopt(sock_guard.sock, SOL_SOCKET, SO_RCVTIMEO,
               reinterpret_cast<const char*>(&timeout_ms), sizeof(timeout_ms));
    DWORD send_timeout_ms = static_cast<DWORD>(clamp_ms(options.timeouts.send_ms));
    setsockopt(sock_guard.sock, SOL_SOCKET, SO_SNDTIMEO,
               reinterpret_cast<const char*>(&send_timeout_ms), sizeof(send_timeout_ms));

    if (!detail::connect_with_timeout(
            sock_guard.sock, reinterpret_cast<const sockaddr*>(&storage), addrlen,
            options, res))
        return res;

    // Optional Schannel handshake with explicit target name (SNI).
    detail::TlsConnection tls;
    if (https) {
        if (!detail::acquire_client_cred(tls, options, res)) return res;
        if (!detail::tls_handshake(sock_guard.sock, tls, server_name, options, res))
            return res;
        SECURITY_STATUS sc = QueryContextAttributesW(
            &tls.ctx.ctx, SECPKG_ATTR_STREAM_SIZES, &tls.sizes);
        if (sc != SEC_E_OK || tls.sizes.cbMaximumMessage == 0) {
            res.sc_error = sc;
            detail::set_result(res, Outcome::tls_handshake_failed, "handshake");
            return res;
        }
    }

    // Send one GET; response-body size is bounded by the caller's cap.
    std::string request = detail::build_request(path, authority, headers);
    if (https) {
        if (!detail::tls_send_all(sock_guard.sock, tls, request, options, res))
            return res;
    } else {
        if (!detail::send_raw(sock_guard.sock, request.data(), request.size(),
                              options, res))
            return res;
    }

    return detail::read_response(sock_guard.sock, https, tls, options, res);
}

// ---- Public entry points --------------------------------------------------
// Task-specified shapes. `headers` must not contain Host/Content-Length/
// Transfer-Encoding/Connection (rejected above). Timeouts/stop/caps ride
// in Options (the positional overloads below take them directly).

inline Result pinned_http_get(const std::string& connect_ip,
                              const std::string& authority_host_header,
                              unsigned port, const std::string& path,
                              const std::map<std::string, std::string>& headers,
                              const Timeouts& timeouts,
                              const std::atomic<bool>* stop_flag,
                              const Options& options = Options{}) {
    Options opts = options;
    opts.timeouts = timeouts;
    if (stop_flag) opts.stop_flag = stop_flag;
    return pinned_get(false, connect_ip, "", authority_host_header, port, path,
                      headers, opts);
}

inline Result pinned_https_get(const std::string& connect_ip,
                               const std::string& server_name,
                               const std::string& authority_host_header,
                               unsigned port, const std::string& path,
                               const std::map<std::string, std::string>& headers,
                               const Timeouts& timeouts,
                               const std::atomic<bool>* stop_flag,
                               const Options& options = Options{}) {
    Options opts = options;
    opts.timeouts = timeouts;
    if (stop_flag) opts.stop_flag = stop_flag;
    return pinned_get(true, connect_ip, server_name, authority_host_header,
                      port, path, headers, opts);
}

// Options-first forms (full control of caps, ALPN, extra root store).
inline Result pinned_http_get(const std::string& connect_ip,
                              const std::string& authority_host_header,
                              unsigned port, const std::string& path,
                              const std::map<std::string, std::string>& headers,
                              const Options& options) {
    return pinned_get(false, connect_ip, "", authority_host_header, port, path,
                      headers, options);
}

inline Result pinned_https_get(const std::string& connect_ip,
                               const std::string& server_name,
                               const std::string& authority_host_header,
                               unsigned port, const std::string& path,
                               const std::map<std::string, std::string>& headers,
                               const Options& options) {
    return pinned_get(true, connect_ip, server_name, authority_host_header,
                      port, path, headers, options);
}

// ConnectPlan forms: the IP/authority/server-name triple comes from a
// capture_parity ConnectPlan built by plan_connect(). For https-by-
// hostname plans (custom_transport_required, pinned=false under
// WinHTTP honesty rules) this transport is what makes the dialed
// address + SNI/cert-name split honest at runtime; the static
// is_genuinely_pinned() rule in capture_parity.h is deliberately NOT
// redefined here. Refuses proxied plans and any plan without an
// explicit direct-only attestation in Options.
inline Result pinned_get_plan(const capture_parity::ConnectPlan& plan,
                              const std::string& path,
                              const std::map<std::string, std::string>& headers,
                              const Options& options) {
    Result res;
    if (options.use_proxy || plan.use_proxy) {
        detail::set_result(res, Outcome::refused_proxy, "validate");
        return res;
    }
    if (!options.direct_only_attested) {
        detail::set_result(res, Outcome::refused_not_attested, "validate");
        return res;
    }
    if (!plan.valid()) {
        detail::set_result(res, Outcome::invalid_argument, "validate");
        return res;
    }
    return pinned_get(plan.endpoint.https, plan.connect_address,
                      plan.server_name, plan.authority, plan.endpoint.port,
                      path, headers, options);
}

} // namespace pinned_probe
