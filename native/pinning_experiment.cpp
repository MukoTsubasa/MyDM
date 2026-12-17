// Standalone WINHTTP_OPTION_RESOLUTION_HOSTNAME (165) experiment.
//
// This program is NOT part of the MyDM application build. It exists to
// answer, empirically, the question left open by CAPTURE_PINNING_SPIKE.md
// Option 4: when the WinHttpConnect name and the resolution hostname
// differ, which name drives (a) the dialed address, (b) TLS SNI and
// certificate-name verification, and (c) the Host header?
//
// It deliberately never sets any ignore-certificate security flag:
// certificate verification must stay fully enabled or the experiment
// proves nothing.
// The session is WINHTTP_ACCESS_TYPE_NO_PROXY so a system proxy cannot
// silently become the resolver. Redirects are disabled (manual hops).
//
// Usage:
//   pinning_experiment.exe <mode-label> <connect-host> <port> <path>
//       <resolution-hostname|-> <host-header-value|-> <secure 0|1>
//
// Output is key=value lines on stdout. Network/TLS failures are normal
// experimental outcomes and are reported as fields (exit code stays 0);
// only a malformed invocation exits non-zero.

#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <winhttp.h>

#include <cstdio>
#include <string>

namespace {

std::wstring Wide(const char* text) {
    if (!text || !*text) return std::wstring();
    int need = MultiByteToWideChar(CP_UTF8, 0, text, -1, nullptr, 0);
    if (need <= 1) return std::wstring(text, text + std::string(text).size());
    std::wstring out(static_cast<size_t>(need - 1), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text, -1, out.data(), need);
    return out;
}

const char* ErrorName(DWORD code) {
    switch (code) {
        case ERROR_WINHTTP_NAME_NOT_RESOLVED: return "NAME_NOT_RESOLVED";
        case ERROR_WINHTTP_CANNOT_CONNECT: return "CANNOT_CONNECT";
        case ERROR_WINHTTP_CONNECTION_ERROR: return "CONNECTION_ERROR";
        case ERROR_WINHTTP_SECURE_CERT_DATE_INVALID: return "SECURE_CERT_DATE_INVALID";
        case ERROR_WINHTTP_SECURE_CERT_CN_INVALID: return "SECURE_CERT_CN_INVALID";
        case ERROR_WINHTTP_SECURE_INVALID_CA: return "SECURE_INVALID_CA";
        case ERROR_WINHTTP_SECURE_CERT_REV_FAILED: return "SECURE_CERT_REV_FAILED";
        case ERROR_WINHTTP_SECURE_CHANNEL_ERROR: return "SECURE_CHANNEL_ERROR";
        case ERROR_WINHTTP_SECURE_INVALID_CERT: return "SECURE_INVALID_CERT";
        case ERROR_WINHTTP_SECURE_FAILURE: return "SECURE_FAILURE";
        case ERROR_WINHTTP_SECURE_CERT_WRONG_USAGE: return "SECURE_CERT_WRONG_USAGE";
        case ERROR_WINHTTP_OPERATION_CANCELLED: return "OPERATION_CANCELLED";
        case ERROR_WINHTTP_TIMEOUT: return "TIMEOUT";
        case ERROR_WINHTTP_INVALID_OPTION: return "INVALID_OPTION";
        case ERROR_WINHTTP_OPTION_NOT_SETTABLE: return "OPTION_NOT_SETTABLE";
        default: return "OTHER";
    }
}

// Coarse classification used by the Python harness to tell "name does not
// match the presented cert" apart from "name matches but CA untrusted".
const char* CertClass(DWORD code) {
    switch (code) {
        case ERROR_WINHTTP_SECURE_CERT_CN_INVALID: return "cn_invalid";
        case ERROR_WINHTTP_SECURE_INVALID_CA: return "invalid_ca";
        case ERROR_WINHTTP_SECURE_CERT_DATE_INVALID: return "cert_date_invalid";
        case ERROR_WINHTTP_SECURE_CERT_WRONG_USAGE: return "cert_wrong_usage";
        case ERROR_WINHTTP_SECURE_INVALID_CERT: return "invalid_cert";
        case ERROR_WINHTTP_SECURE_CHANNEL_ERROR: return "secure_channel_error";
        case ERROR_WINHTTP_SECURE_FAILURE: return "secure_failure";
        default: return "none";
    }
}

struct HandleGuard {
    HINTERNET h = nullptr;
    ~HandleGuard() { if (h) WinHttpCloseHandle(h); }
    explicit operator bool() const { return h != nullptr; }
};

void PrintConnectionInfo(HINTERNET request) {
    WINHTTP_CONNECTION_INFO info{};
    info.cbSize = sizeof(info);
    DWORD bytes = sizeof(info);
    if (!WinHttpQueryOption(request, WINHTTP_OPTION_CONNECTION_INFO,
                            &info, &bytes)) {
        std::printf("connection_info=unavailable\n");
        return;
    }
    char ip[128] = "";
    unsigned short port = 0;
    const SOCKADDR* remote = reinterpret_cast<const SOCKADDR*>(&info.RemoteAddress);
    if (remote->sa_family == AF_INET) {
        const sockaddr_in* in = reinterpret_cast<const sockaddr_in*>(remote);
        inet_ntop(AF_INET, &in->sin_addr, ip, sizeof(ip));
        port = ntohs(in->sin_port);
    } else if (remote->sa_family == AF_INET6) {
        const sockaddr_in6* in6 = reinterpret_cast<const sockaddr_in6*>(remote);
        inet_ntop(AF_INET6, &in6->sin6_addr, ip, sizeof(ip));
        port = ntohs(in6->sin6_port);
    }
    std::printf("connection_info_remote=%s:%u\n", ip, port);
}

}  // namespace

int main(int argc, char* argv[]) {
    if (argc != 8) {
        std::fprintf(stderr,
            "usage: pinning_experiment <mode> <connect-host> <port> <path> "
            "<resolution-hostname|-> <host-header-value|-> <secure 0|1>\n");
        return 2;
    }
    const char* mode = argv[1];
    std::wstring connect_host = Wide(argv[2]);
    int port = std::atoi(argv[3]);
    std::wstring path = Wide(argv[4]);
    std::string resolution_arg = argv[5];
    std::string host_header_arg = argv[6];
    bool secure = std::string(argv[7]) == "1";
    bool have_resolution = resolution_arg != "-";
    bool have_host_header = host_header_arg != "-" && !host_header_arg.empty();
    std::wstring resolution = Wide(resolution_arg.c_str());

    const ULONGLONG started = GetTickCount64();
    std::printf("mode=%s\n", mode);
    std::printf("connect_host=%s\n", argv[2]);
    std::printf("port=%d\n", port);
    std::printf("secure=%d\n", secure ? 1 : 0);
    std::printf("no_proxy_session=1\n");
    std::printf("resolution_hostname=%s\n",
                have_resolution ? resolution_arg.c_str() : "(unset)");
    std::printf("host_header=%s\n",
                have_host_header ? host_header_arg.c_str() : "(unset)");

    const char* stage = "open_session";
    DWORD error = ERROR_SUCCESS;
    DWORD status = 0;
    std::string body;
    bool received = false;

    auto fail = [&](const char* at, DWORD code) {
        stage = at;
        error = code;
    };

    HandleGuard session;
    session.h = WinHttpOpen(L"MyDM-PinningExperiment/1.0",
                            WINHTTP_ACCESS_TYPE_NO_PROXY,
                            WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    if (!session) {
        fail("open_session", GetLastError());
    } else {
        // Bounded timeouts everywhere: resolve/connect/send/receive.
        WinHttpSetTimeouts(session.h, 5000, 5000, 5000, 5000);

        stage = "connect";
        HandleGuard connection;
        connection.h = WinHttpConnect(session.h, connect_host.c_str(),
                                      static_cast<INTERNET_PORT>(port), 0);
        if (!connection) {
            fail("connect", GetLastError());
        } else {
            stage = "open_request";
            HandleGuard request;
            request.h = WinHttpOpenRequest(
                connection.h, L"GET", path.c_str(), nullptr,
                WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES,
                secure ? WINHTTP_FLAG_SECURE : 0);
            if (!request) {
                fail("open_request", GetLastError());
            } else {
                // Manual hops only: a redirect must never silently
                // re-resolve under a name we did not plan for.
                DWORD disabled = WINHTTP_DISABLE_REDIRECTS;
                BOOL disable_ok = WinHttpSetOption(
                    request.h, WINHTTP_OPTION_DISABLE_FEATURE,
                    &disabled, sizeof(disabled));
                std::printf("disable_redirects_ok=%d\n", disable_ok ? 1 : 0);
                std::printf("disable_redirects_error=%lu\n",
                            static_cast<unsigned long>(
                                disable_ok ? ERROR_SUCCESS : GetLastError()));

                // Is option 165 supported by this WinHTTP build at all?
                // (WINHTTP_OPTION_FEATURE_SUPPORTED takes the option
                // number in a DWORD buffer.) INVALID_OPTION on set is
                // also the documented answer when unsupported.
                {
                    DWORD supported = WINHTTP_OPTION_RESOLUTION_HOSTNAME;
                    DWORD slen = sizeof(supported);
                    BOOL qok = WinHttpQueryOption(
                        request.h, WINHTTP_OPTION_FEATURE_SUPPORTED,
                        &supported, &slen);
                    std::printf("feature_supported_165_query_ok=%d\n",
                                qok ? 1 : 0);
                    std::printf("feature_supported_165_error=%lu\n",
                                static_cast<unsigned long>(
                                    qok ? ERROR_SUCCESS : GetLastError()));
                    std::printf("feature_supported_165_value=%lu\n",
                                static_cast<unsigned long>(supported));
                }

                int resolution_applied = 0;
                if (have_resolution) {
                    // Probe the possible buffer-length conventions BEFORE
                    // send and report which one WinHTTP accepted (first
                    // success wins and is the one in effect for send;
                    // none is assumed). On the first empirical run both
                    // the plain byte-length and plain character-length
                    // forms returned ERROR_WINHTTP_INVALID_OPTION (12009),
                    // so the null-inclusive forms are probed too.
                    struct Form { const char* name; const void* buffer; size_t length; };
                    wchar_t* wide_ptr = resolution.data();
                    const Form forms[] = {
                        {"bytes", resolution.data(), resolution.size() * sizeof(wchar_t)},
                        {"chars", resolution.data(), resolution.size()},
                        {"bytes_null", resolution.data(), (resolution.size() + 1) * sizeof(wchar_t)},
                        {"chars_null", resolution.data(), resolution.size() + 1},
                        {"ansi", resolution_arg.c_str(), resolution_arg.size()},
                        {"ansi_null", resolution_arg.c_str(), resolution_arg.size() + 1},
                        {"ptr", &wide_ptr, sizeof(wchar_t*)},
                    };
                    // The request handle rejected every form with
                    // INVALID_OPTION (12009) in the first runs, so also
                    // probe the connect and session handles (all before
                    // send) and record exactly which pairing accepted.
                    struct Target { const char* name; HINTERNET handle; };
                    const Target targets[] = {
                        {"request", request.h},
                        {"connect", connection.h},
                        {"session", session.h},
                    };
                    BOOL ok = FALSE;
                    DWORD last_error = ERROR_SUCCESS;
                    for (const Target& target : targets) {
                        for (const Form& form : forms) {
                            ok = WinHttpSetOption(
                                target.handle,
                                WINHTTP_OPTION_RESOLUTION_HOSTNAME,
                                const_cast<void*>(form.buffer),
                                static_cast<DWORD>(form.length));
                            last_error = ok ? ERROR_SUCCESS : GetLastError();
                            std::printf("set_resolution_%s_%s_ok=%d\n",
                                        target.name, form.name, ok ? 1 : 0);
                            std::printf("set_resolution_%s_%s_error=%lu\n",
                                        target.name, form.name,
                                        static_cast<unsigned long>(last_error));
                            if (ok) break;
                        }
                        if (ok) break;
                    }
                    resolution_applied = ok ? 1 : 0;
                    if (!ok) fail("set_resolution_hostname", last_error);
                }
                std::printf("resolution_hostname_applied=%d\n",
                            resolution_applied);

                if (!error && have_host_header) {
                    std::wstring line = L"Host: " + Wide(host_header_arg.c_str());
                    if (!WinHttpAddRequestHeaders(
                            request.h, line.c_str(), DWORD(-1),
                            WINHTTP_ADDREQ_FLAG_ADD |
                                WINHTTP_ADDREQ_FLAG_REPLACE)) {
                        fail("add_host_header", GetLastError());
                    } else {
                        std::printf("host_header_applied=1\n");
                    }
                }

                if (!error) stage = "send";
                if (!error &&
                    !WinHttpSendRequest(request.h, WINHTTP_NO_ADDITIONAL_HEADERS,
                                        0, WINHTTP_NO_REQUEST_DATA, 0, 0, 0)) {
                    fail("send", GetLastError());
                }
                if (!error) {
                    stage = "receive";
                    if (!WinHttpReceiveResponse(request.h, nullptr)) {
                        fail("receive", GetLastError());
                    } else {
                        received = true;
                        DWORD sbytes = sizeof(status);
                        WinHttpQueryHeaders(
                            request.h,
                            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                            WINHTTP_HEADER_NAME_BY_INDEX, &status, &sbytes,
                            WINHTTP_NO_HEADER_INDEX);
                        char chunk[4096];
                        DWORD read = 0;
                        stage = "read";
                        while (body.size() < 65536 &&
                               WinHttpReadData(request.h, chunk, sizeof(chunk),
                                               &read) && read > 0) {
                            body.append(chunk, read);
                        }
                        if (!error && GetLastError() != ERROR_SUCCESS &&
                            body.empty()) {
                            // WinHttpReadData ended the loop; a clean EOF
                            // reports success, anything else is recorded
                            // but does not retract a received response.
                        }
                    }
                }
                // Best-effort dialed-address audit, also on TLS failure.
                PrintConnectionInfo(request.h);
            }
        }
    }

    std::printf("outcome=%s\n", received ? "response_received" : "failed");
    std::printf("failed_stage=%s\n", received ? "(none)" : stage);
    std::printf("error_code=%lu\n", static_cast<unsigned long>(error));
    std::printf("error_name=%s\n", ErrorName(error));
    std::printf("cert_class=%s\n", CertClass(error));
    std::printf("status=%lu\n", static_cast<unsigned long>(status));
    std::printf("body_len=%zu\n", body.size());
    std::printf("body_marker=%d\n",
                body.find("PINNING_EXPERIMENT_OK") != std::string::npos ? 1 : 0);
    std::printf("elapsed_ms=%llu\n",
                static_cast<unsigned long long>(GetTickCount64() - started));
    std::fflush(stdout);
    return 0;
}
