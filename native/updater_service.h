#pragma once

// Live updater execution service (future main.cpp wiring; NOT wired this
// round -- main.cpp, the installer and the installed Beta are untouched).
//
// This header drives the pure plans in update_parity.h against real Win32
// primitives: bounded WinHTTP feed/package transfer, BCrypt SHA-256 over
// the staged file, WinVerifyTrust Authenticode verification, exe/db
// backups, an app-exited-gated rename install, a `--self-test` health
// launch, and rollback-plan execution. Every decision that is already
// decidable purely (manifest validation, staged verification, executor
// checklist advances, elevation/wait, health and rollback eligibility) is
// delegated to update_parity.h; this header only supplies measured facts
// and performs the side effects those decisions allow.
//
// Redirect choice (stated deliberately): redirects are DISABLED entirely.
// The WinHTTP request sets WINHTTP_OPTION_REDIRECT_POLICY_NEVER and any
// 3xx is treated as a failed status (feed) / failed download (package).
// Manual cross-host redirect chasing (as main.cpp's download engine does
// with DNS validation) is not reimplemented here: a fixed HTTPS feed and
// package URL need no redirect, and refusing one is fail-closed.
//
// Signature verifier seam: by default signatures are checked with
// WinVerifyTrust(GENERIC_VERIFY_V2) (see verify_authenticode_file()).
// Config::signature_callback may replace that check -- it exists for
// tests and for a future custom signer -- and must fill AuthenticodeFacts;
// the wintrust_verdict() mapping still decides. Production wiring must
// leave it null.
//
// Package shape: the manifest names a .zip package. After
// verify_staged() passes and the final StagedPlan/checklist allow (and
// the executor has advanced to Stage::staged, before any backup side
// effect), run_update_check() extracts the unique payload exe
// (config.payload_exe_basename, default "MyDM.exe") from the staged
// zip via zip_extract.h's extract_payload_to_file() under
// config.zip_limits, using the production native inflate decoder by
// default (no zlib / -lz). On ANY extraction failure the staged zip
// and the partial payload are deleted and the run fails BEFORE any
// backup or rename side effect; a non-ZIP staged file therefore fails
// closed in production. The install rename then moves the EXTRACTED
// payload (not the zip) into place, and rollback clears both the
// staged zip and any leftover extracted payload. The one exception is
// the clearly marked TEST-ONLY seam
// config.allow_nonzip_stub_package_for_tests (default false): when a
// test harness sets it, a raw stub-exe staged file is renamed directly
// as before. Production wiring must never set it.
//
// Known remaining gap (documented, not hidden): the Authenticode /
// wintrust_verdict facts are measured on the STAGED PACKAGE file
// exactly as before (verify_staged() over the zip's size/hash). Real
// WinVerifyTrust will not chain-trust an unsigned .zip container, so
// a signed-package feed needs a follow-up decision (e.g. verify the
// extracted payload exe instead/in addition); test harnesses use the
// signature_callback seam, which must stay null in production.
//
// Link requirements for a TU including this header:
//   winhttp.lib  (WinHTTP feed/download)
//   bcrypt.lib   (BCrypt SHA-256) -- already in native/build.ps1
//   wintrust.lib (WinVerifyTrust) -- NOT yet in native/build.ps1
//   crypt32.lib  (signer-cert publisher extraction) -- NOT yet in build.ps1
//   (zip_extract.h adds NO library: its native inflate decoder is
//    header-only; kernel32 only, already linked by every Win32 TU)
// build.ps1 currently links -lwinhttp -lbcrypt; integration must add
// -lwintrust -lcrypt32 (see final report). The test harness in
// tests/test_native_update_service.py links all four explicitly.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <winhttp.h>
#include <bcrypt.h>
#include <wintrust.h>
#include <softpub.h>
#include <wincrypt.h>

#include "update_parity.h"
#include "zip_extract.h"

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace updater_service {

using namespace update_parity;

// ---------------------------------------------------------------------------
// Small conversion / path helpers (own names; no main.cpp dependency)
// ---------------------------------------------------------------------------

inline std::string wide_to_utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                                nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string out(size_t(n), '\0');
    if (!WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                             out.data(), n, nullptr, nullptr))
        return {};
    return out;
}
inline std::wstring utf8_to_wide(const std::string& value) {
    if (value.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                                int(value.size()), nullptr, 0);
    if (n <= 0) return {};
    std::wstring out(size_t(n), L'\0');
    if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                             int(value.size()), out.data(), n))
        return {};
    return out;
}
inline std::wstring parent_dir_of(const std::wstring& path) {
    size_t slash = path.find_last_of(L"/\\");
    if (slash == std::wstring::npos) return L"";
    return path.substr(0, slash);
}
inline bool ensure_directory(const std::wstring& dir_in) {
    if (dir_in.empty()) return false;
    std::wstring dir = dir_in;
    while (dir.size() > 3 && (dir.back() == L'/' || dir.back() == L'\\'))
        dir.pop_back();
    DWORD attrs = GetFileAttributesW(dir.c_str());
    if (attrs != INVALID_FILE_ATTRIBUTES &&
        (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0)
        return true;
    std::wstring parent = parent_dir_of(dir);
    if (!parent.empty() && parent != dir && !ensure_directory(parent))
        return false;
    if (CreateDirectoryW(dir.c_str(), nullptr)) return true;
    attrs = GetFileAttributesW(dir.c_str());
    return GetLastError() == ERROR_ALREADY_EXISTS &&
           attrs != INVALID_FILE_ATTRIBUTES &&
           (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0;
}
inline bool ensure_parent_directory(const std::wstring& path) {
    std::wstring parent = parent_dir_of(path);
    return parent.empty() || ensure_directory(parent);
}
inline bool file_exists_w(const std::wstring& path) {
    return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES;
}
inline bool delete_file_if_exists(const std::wstring& path) {
    if (!file_exists_w(path)) return true;
    return DeleteFileW(path.c_str()) != 0;
}
inline std::int64_t file_size_w(const std::wstring& path, bool& ok) {
    ok = false;
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return 0;
    LARGE_INTEGER size{};
    bool good = GetFileSizeEx(h, &size) != 0;
    CloseHandle(h);
    ok = good;
    return good ? std::int64_t(size.QuadPart) : 0;
}

// ---------------------------------------------------------------------------
// BCrypt SHA-256 over a file (streaming; never loads the whole file)
// ---------------------------------------------------------------------------

inline bool sha256_file(const std::wstring& path, std::string& hex_out,
                        std::int64_t& size_out) {
    hex_out.clear();
    size_out = 0;
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    bool ok = BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM,
                                          nullptr, 0) == 0 &&
              BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) == 0;
    std::vector<unsigned char> buffer(64 * 1024);
    std::int64_t total = 0;
    while (ok) {
        DWORD read = 0;
        if (!ReadFile(file, buffer.data(), DWORD(buffer.size()), &read, nullptr))
            { ok = false; break; }
        if (read == 0) break;
        total += read;
        if (BCryptHashData(hash, buffer.data(), read, 0) != 0) { ok = false; break; }
    }
    unsigned char digest[32];
    if (ok) ok = BCryptFinishHash(hash, digest, sizeof(digest), 0) == 0;
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    CloseHandle(file);
    if (!ok) return false;
    static const char* kHex = "0123456789abcdef";
    hex_out.resize(64);
    for (size_t i = 0; i < sizeof(digest); ++i) {
        hex_out[2 * i] = kHex[digest[i] >> 4];
        hex_out[2 * i + 1] = kHex[digest[i] & 0xf];
    }
    size_out = total;
    return true;
}

// Bounded whole-file read used ONLY for the (small, capped) feed document.
// Packages are never read whole: see winhttp_download_to_file().
inline bool read_file_bounded(const std::wstring& path, std::int64_t max_bytes,
                              std::string& out) {
    out.clear();
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    bool ok = true;
    std::vector<char> buffer(64 * 1024);
    std::int64_t total = 0;
    while (ok) {
        DWORD read = 0;
        if (!ReadFile(file, buffer.data(), DWORD(buffer.size()), &read, nullptr)) { ok = false; break; }
        if (read == 0) break;
        total += read;
        if (total > max_bytes) { ok = false; break; }
        out.append(buffer.data(), read);
    }
    CloseHandle(file);
    if (!ok) out.clear();
    return ok;
}

// ---------------------------------------------------------------------------
// WinHTTP helpers (bounded; redirects disabled; RAII handles)
// ---------------------------------------------------------------------------

struct HttpHandle {
    HINTERNET h = nullptr;
    ~HttpHandle() { if (h) WinHttpCloseHandle(h); }
    HttpHandle() = default;
    HttpHandle(const HttpHandle&) = delete;
    HttpHandle& operator=(const HttpHandle&) = delete;
    HttpHandle(HttpHandle&& other) noexcept : h(other.h) { other.h = nullptr; }
    HttpHandle& operator=(HttpHandle&& other) noexcept {
        if (this != &other) {
            if (h) WinHttpCloseHandle(h);
            h = other.h;
            other.h = nullptr;
        }
        return *this;
    }
    HttpHandle(HINTERNET handle) : h(handle) {}
};
// Session+connection must outlive the request: closing a parent handle
// invalidates children, so callers keep all three alive together.
struct OpenedGetRequest {
    HttpHandle session;
    HttpHandle connection;
    HttpHandle request;
};
inline std::wstring http_header_text(HINTERNET request, DWORD kind) {
    DWORD bytes = 0;
    WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX,
                        nullptr, &bytes, WINHTTP_NO_HEADER_INDEX);
    if (!bytes || bytes > 4096) return L"";
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX,
                             value.data(), &bytes, WINHTTP_NO_HEADER_INDEX))
        return L"";
    value.resize(wcslen(value.c_str()));
    return value;
}
struct ParsedUrl {
    std::wstring host;
    std::wstring path;
    INTERNET_PORT port = 0;
    int scheme = 0; // INTERNET_SCHEME_*
};
inline bool crack_url(const std::wstring& url, ParsedUrl& out) {
    URL_COMPONENTS comp{};
    wchar_t scheme_buf[16] = {};
    wchar_t host_buf[1024] = {};
    wchar_t path_buf[4096] = {};
    wchar_t extra_buf[1024] = {};
    comp.dwStructSize = sizeof(comp);
    comp.lpszScheme = scheme_buf; comp.dwSchemeLength = DWORD(_countof(scheme_buf));
    comp.lpszHostName = host_buf; comp.dwHostNameLength = DWORD(_countof(host_buf));
    comp.lpszUrlPath = path_buf; comp.dwUrlPathLength = DWORD(_countof(path_buf));
    comp.lpszExtraInfo = extra_buf; comp.dwExtraInfoLength = DWORD(_countof(extra_buf));
    if (!WinHttpCrackUrl(url.c_str(), DWORD(url.size()), 0, &comp)) return false;
    out.host.assign(host_buf, comp.dwHostNameLength);
    out.path.assign(path_buf, comp.dwUrlPathLength);
    if (comp.dwExtraInfoLength) out.path.append(extra_buf, comp.dwExtraInfoLength);
    if (out.path.empty()) out.path = L"/";
    out.port = comp.nPort;
    out.scheme = comp.nScheme;
    return !out.host.empty();
}
inline bool is_localhost_http_url(const std::string& url) {
    ParsedUrl p;
    if (!crack_url(utf8_to_wide(url), p)) return false;
    if (p.scheme != INTERNET_SCHEME_HTTP) return false;
    std::wstring host = p.host;
    for (wchar_t& c : host) if (c >= L'A' && c <= L'Z') c = wchar_t(c - L'A' + L'a');
    return host == L"127.0.0.1" || host == L"localhost" || host == L"::1" ||
           host == L"[::1]";
}
// Opens a GET request with redirects disabled. Returns false (fail closed)
// if any step fails, including disabling redirects.
inline bool open_get_request(OpenedGetRequest& out, const std::wstring& url,
                             const std::wstring& user_agent, int timeout_ms,
                             int& status_out, std::string& content_type_out) {
    status_out = 0;
    ParsedUrl parsed;
    if (!crack_url(url, parsed)) return false;
    HttpHandle session{WinHttpOpen(user_agent.c_str(),
        WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, WINHTTP_NO_PROXY_NAME,
        WINHTTP_NO_PROXY_BYPASS, 0)};
    if (!session.h) return false;
    WinHttpSetTimeouts(session.h, timeout_ms, timeout_ms, timeout_ms, timeout_ms * 3);
    HttpHandle connection{WinHttpConnect(session.h, parsed.host.c_str(),
                                         parsed.port, 0)};
    if (!connection.h) return false;
    HttpHandle request{WinHttpOpenRequest(connection.h, L"GET", parsed.path.c_str(),
        nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES,
        parsed.scheme == INTERNET_SCHEME_HTTPS ? WINHTTP_FLAG_SECURE : 0)};
    if (!request.h) return false;
    DWORD policy = WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
    if (WinHttpSetOption(request.h, WINHTTP_OPTION_REDIRECT_POLICY,
                         &policy, sizeof(policy)) != TRUE)
        return false;
    if (!WinHttpSendRequest(request.h, WINHTTP_NO_ADDITIONAL_HEADERS, 0,
                            WINHTTP_NO_REQUEST_DATA, 0, 0, 0) ||
        !WinHttpReceiveResponse(request.h, nullptr))
        return false;
    DWORD status = 0, bytes = sizeof(status);
    if (!WinHttpQueryHeaders(request.h,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            WINHTTP_HEADER_NAME_BY_INDEX, &status, &bytes,
            WINHTTP_NO_HEADER_INDEX))
        return false;
    status_out = int(status);
    content_type_out = wide_to_utf8(
        http_header_text(request.h, WINHTTP_QUERY_CONTENT_TYPE));
    out.session = std::move(session);
    out.connection = std::move(connection);
    out.request = std::move(request);
    return true;
}
// Bounded in-memory GET (feed documents only; max_bytes enforced).
inline bool winhttp_get_bounded(const std::wstring& url,
                                const std::wstring& user_agent,
                                int timeout_ms, std::int64_t max_bytes,
                                std::string& body_out, int& status_out,
                                std::string& content_type_out) {
    body_out.clear();
    OpenedGetRequest opened;
    if (!open_get_request(opened, url, user_agent, timeout_ms, status_out,
                          content_type_out))
        return false;
    HttpHandle& request = opened.request;
    if (status_out != 200) return true; // transport worked; caller classifies
    std::vector<char> buffer(64 * 1024);
    std::int64_t total = 0;
    for (;;) {
        DWORD available = 0, count = 0;
        if (!WinHttpQueryDataAvailable(request.h, &available)) return false;
        if (available == 0) break;
        DWORD want = DWORD(std::min<std::int64_t>(
            std::min<std::int64_t>(available, std::int64_t(buffer.size())),
            max_bytes - total + 1));
        if (want == 0) return false;
        if (!WinHttpReadData(request.h, buffer.data(), want, &count) || !count)
            return false;
        total += count;
        if (total > max_bytes) return false;
        body_out.append(buffer.data(), count);
    }
    return true;
}
// Streaming GET to a file (package download). Writes to dest as given
// (caller passes a ".part" path), counts bytes, aborts past max_bytes.
inline bool winhttp_download_to_file(const std::wstring& url,
                                     const std::wstring& user_agent,
                                     int timeout_ms, std::int64_t max_bytes,
                                     const std::wstring& dest,
                                     std::int64_t& measured_out,
                                     int& status_out) {
    measured_out = 0;
    status_out = 0;
    std::string content_type;
    OpenedGetRequest opened;
    if (!open_get_request(opened, url, user_agent, timeout_ms, status_out,
                          content_type))
        return false;
    HttpHandle& request = opened.request;
    if (status_out != 200) return false;
    if (!ensure_parent_directory(dest)) return false;
    HANDLE file = CreateFileW(dest.c_str(), GENERIC_WRITE, 0, nullptr,
                              CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    bool ok = true;
    std::vector<char> buffer(64 * 1024);
    std::int64_t total = 0;
    while (ok) {
        DWORD available = 0, count = 0, written = 0;
        if (!WinHttpQueryDataAvailable(request.h, &available)) { ok = false; break; }
        if (available == 0) break;
        DWORD want = DWORD(std::min<std::int64_t>(
            std::min<std::int64_t>(available, std::int64_t(buffer.size())),
            max_bytes - total + 1));
        if (!WinHttpReadData(request.h, buffer.data(), want, &count) || !count ||
            !WriteFile(file, buffer.data(), count, &written, nullptr) ||
            count != written) { ok = false; break; }
        total += count;
        if (total > max_bytes) { ok = false; break; }
    }
    if (ok && !FlushFileBuffers(file)) ok = false;
    CloseHandle(file);
    if (!ok) delete_file_if_exists(dest);
    measured_out = total;
    return ok;
}
// Streaming local-file copy with the same bound (local package mirror /
// tests). Caller supplies a ".part" destination.
inline bool copy_file_bounded(const std::wstring& src, const std::wstring& dest,
                              std::int64_t max_bytes,
                              std::int64_t& measured_out) {
    measured_out = 0;
    HANDLE in = CreateFileW(src.c_str(), GENERIC_READ,
                            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                            nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (in == INVALID_HANDLE_VALUE) return false;
    if (!ensure_parent_directory(dest)) { CloseHandle(in); return false; }
    HANDLE out = CreateFileW(dest.c_str(), GENERIC_WRITE, 0, nullptr,
                             CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (out == INVALID_HANDLE_VALUE) { CloseHandle(in); return false; }
    bool ok = true;
    std::vector<char> buffer(64 * 1024);
    std::int64_t total = 0;
    while (ok) {
        DWORD read = 0, written = 0;
        if (!ReadFile(in, buffer.data(), DWORD(buffer.size()), &read, nullptr)) { ok = false; break; }
        if (read == 0) break;
        total += read;
        if (total > max_bytes ||
            !WriteFile(out, buffer.data(), read, &written, nullptr) ||
            written != read) { ok = false; break; }
    }
    if (ok && !FlushFileBuffers(out)) ok = false;
    CloseHandle(out);
    CloseHandle(in);
    if (!ok) delete_file_if_exists(dest);
    measured_out = total;
    return ok;
}

// ---------------------------------------------------------------------------
// Authenticode via WinVerifyTrust (+ signer-cert publisher extraction)
// ---------------------------------------------------------------------------

inline std::string extract_signer_publisher(const std::wstring& path) {
    HCERTSTORE store = nullptr;
    HCRYPTMSG msg = nullptr;
    const void* context = nullptr;
    DWORD encoding = 0, content_type = 0, format_type = 0;
    if (!CryptQueryObject(CERT_QUERY_OBJECT_FILE, path.c_str(),
            CERT_QUERY_CONTENT_FLAG_PKCS7_SIGNED_EMBED |
            CERT_QUERY_CONTENT_FLAG_CERT,
            CERT_QUERY_FORMAT_FLAG_BINARY, 0, &encoding, &content_type,
            &format_type, &store, &msg, &context))
        return {};
    std::string publisher;
    if (msg) {
        DWORD signer_len = 0;
        CryptMsgGetParam(msg, CMSG_SIGNER_INFO_PARAM, 0, nullptr, &signer_len);
        if (signer_len) {
            std::vector<unsigned char> signer(signer_len);
            if (CryptMsgGetParam(msg, CMSG_SIGNER_INFO_PARAM, 0, signer.data(),
                                 &signer_len)) {
                auto* info = reinterpret_cast<PCMSG_SIGNER_INFO>(signer.data());
                // CERT_INFO begins with its Subject name blob, which is
                // exactly the signer's Issuer blob layout used for lookup.
                PCCERT_CONTEXT cert = CertGetSubjectCertificateFromStore(
                    store, encoding,
                    reinterpret_cast<PCERT_INFO>(&info->Issuer));
                if (cert) {
                    DWORD len = CertNameToStrW(
                        cert->dwCertEncodingType, &cert->pCertInfo->Subject,
                        CERT_X500_NAME_STR | CERT_NAME_STR_COMMA_FLAG,
                        nullptr, 0);
                    if (len > 1) {
                        std::wstring subject(len - 1, L'\0');
                        if (CertNameToStrW(cert->dwCertEncodingType,
                                           &cert->pCertInfo->Subject,
                                           CERT_X500_NAME_STR |
                                           CERT_NAME_STR_COMMA_FLAG,
                                           subject.data(), len))
                            publisher = wide_to_utf8(subject);
                    }
                    CertFreeCertificateContext(cert);
                }
            }
        }
    }
    if (context) CertFreeCertificateContext(
        reinterpret_cast<PCCERT_CONTEXT>(context));
    if (msg) CryptMsgClose(msg);
    if (store) CertCloseStore(store, 0);
    return publisher;
}

// Real WinVerifyTrust check. Fails closed: any error leaves
// chain_trusted == false and wintrust_verdict() will not verify.
// Revocation checking is WTD_REVOKE_NONE (no network revocation fetch in
// the updater path; documented gap for production hardening).
inline AuthenticodeFacts verify_authenticode_file(
        const std::wstring& path, const std::string& manifest_sha256,
        const std::string& measured_file_sha256,
        const std::string& expected_publisher,
        bool publisher_matches_expected) {
    AuthenticodeFacts facts;
    facts.expected_publisher = expected_publisher;
    facts.publisher_matches_expected = publisher_matches_expected;
    facts.manifest_sha256 = manifest_sha256;
    facts.measured_file_sha256 = measured_file_sha256;
    facts.checked = true; // we are about to actually call WinVerifyTrust
    WINTRUST_FILE_INFO file_info{};
    file_info.cbStruct = sizeof(file_info);
    file_info.pcwszFilePath = path.c_str();
    WINTRUST_DATA data{};
    data.cbStruct = sizeof(data);
    data.pPolicyCallbackData = nullptr;
    data.pSIPClientData = nullptr;
    data.dwUIChoice = WTD_UI_NONE;
    data.fdwRevocationChecks = WTD_REVOKE_NONE;
    data.dwUnionChoice = WTD_CHOICE_FILE;
    data.pFile = &file_info;
    data.dwStateAction = WTD_STATEACTION_VERIFY;
    data.hWVTStateData = nullptr;
    data.pwszURLReference = nullptr;
    data.dwProvFlags = WTD_REVOCATION_CHECK_NONE;
    data.dwUIContext = 0;
    GUID kGenericVerifyV2 = WINTRUST_ACTION_GENERIC_VERIFY_V2;
    LONG status = WinVerifyTrust(nullptr, &kGenericVerifyV2, &data);
    facts.chain_trusted = (status == ERROR_SUCCESS);
    data.dwStateAction = WTD_STATEACTION_CLOSE;
    WinVerifyTrust(nullptr, &kGenericVerifyV2, &data);
    if (facts.chain_trusted) {
        std::string publisher = extract_signer_publisher(path);
        if (!publisher.empty()) {
            facts.publisher = publisher;
            if (lower_ascii(publisher) ==
                lower_ascii(trim(expected_publisher)))
                facts.publisher_matches_expected = true;
        } else if (publisher_matches_expected &&
                   !trim(expected_publisher).empty()) {
            // Checked-chain only: the signer subject could not be extracted
            // by this process, so the publisher is the caller-asserted
            // expected publisher (spec'd fallback). wintrust_verdict()
            // still requires a non-placeholder publisher + hash match.
            facts.publisher = expected_publisher;
        }
    }
    return facts;
}

// ---------------------------------------------------------------------------
// Process helpers: PID wait, health `--self-test` launch, db probe
// ---------------------------------------------------------------------------

// True only when the process handle waited out or the process is gone.
// OpenProcess failure other than "no such process" fails closed (false).
inline bool wait_for_pid_exit(DWORD pid, DWORD timeout_ms) {
    if (pid == 0) return false;
    HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (!process) {
        return GetLastError() == ERROR_INVALID_PARAMETER; // already gone
    }
    DWORD result = WaitForSingleObject(process, timeout_ms);
    CloseHandle(process);
    return result == WAIT_OBJECT_0;
}
inline bool plain_db_file_probe(const std::wstring& path) {
    bool ok = false;
    std::int64_t size = file_size_w(path, ok);
    if (!ok || size <= 0) return false;
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    CloseHandle(file);
    return true;
}

// ---------------------------------------------------------------------------
// Configuration / callbacks / result
// ---------------------------------------------------------------------------

using SqlExecCallback = bool (*)(void* ctx, const std::string& sql_utf8);
using ProcessExitedCallback = bool (*)(void* ctx);
using DbProbeCallback = bool (*)(void* ctx, const std::wstring& path);
using SignatureCallback = bool (*)(void* ctx, const std::wstring& path,
                                   AuthenticodeFacts& facts);

struct UpdateServiceConfig {
    // Feed sourcing (resolve_feed_source inputs)
    std::string configured_feed;   // config["update_feed"] equivalent
    std::string local_app_data;    // $LOCALAPPDATA equivalent, may be ""
    std::string home_dir;          // ~ fallback, may be ""
    Expected expected;             // channel/arch/current/signature policy
    // Paths
    std::wstring current_exe_path; // install target (live exe)
    std::wstring current_db_path;  // live sqlite db
    std::wstring staging_dir;
    std::wstring backup_dir;
    std::wstring health_db_path;   // "" = <staging_dir>/updater-health.sqlite3
    // Authenticode expectations (real WinVerifyTrust path)
    std::string expected_publisher;          // "" = none configured
    bool publisher_matches_expected = false; // caller-asserted match fact
    // Caller-observed known-good facts for the CURRENT build. Both must be
    // asserted by the caller; the projected backup markers are built from
    // measured hashes of the current files plus these flags.
    bool current_exe_known_good = false;
    bool current_db_known_good = false;
    // Elevation/wait inputs for elevation_wait_decision()
    bool install_dir_writable_checked = false;
    bool install_dir_writable = false;
    std::string running_exe_path; // "" = no running exe observed
    // App-exited determination, in precedence order:
    //   process_exited_callback > app_pid wait > app_exited caller fact.
    ProcessExitedCallback process_exited_callback = nullptr;
    void* process_exited_ctx = nullptr;
    DWORD app_pid = 0;
    bool app_exited = false;
    DWORD app_exit_timeout_ms = 30000;
    // DB backup: callback (VACUUM INTO) takes precedence; otherwise a file
    // copy is allowed only when the caller asserts the DB is closed.
    SqlExecCallback db_exec_callback = nullptr;
    void* db_exec_ctx = nullptr;
    bool db_file_copy_when_closed = false;
    // Health db-open probe override (null = plain file probe).
    DbProbeCallback db_probe_callback = nullptr;
    void* db_probe_ctx = nullptr;
    // Signature verifier override (null = real WinVerifyTrust).
    SignatureCallback signature_callback = nullptr;
    void* signature_ctx = nullptr;
    // Test/local-mirror seams (defaults keep production fail-closed):
    // allow_insecure_localhost_http permits an http://127.0.0.1|localhost
    // feed and, when localhost_http_base is set, rewrites the validated
    // https package URL onto that base (base + "/" + package basename).
    // local_package_path, when set, copies that file instead of fetching.
    bool allow_insecure_localhost_http = false;
    std::string localhost_http_base; // e.g. http://127.0.0.1:8080
    std::wstring local_package_path;
    // ZIP extraction of the staged package (production path): the
    // unique payload_exe_basename member is extracted under zip_limits
    // to "<staged>.extracted.exe" and THAT file is renamed into place.
    // decompress_callback=null + use_default_decompress=true selects
    // zip_extract's native inflate decoder (no -lz needed).
    zip_extract::ZipLimits zip_limits;
    std::string payload_exe_basename = "MyDM.exe";
    zip_extract::DecompressCallback decompress_callback = nullptr;
    void* decompress_ctx = nullptr;
    bool use_default_decompress = true;
    // TEST-ONLY seam (default false; production must never set it):
    // when true, a non-ZIP raw stub-exe staged package is renamed
    // directly instead of failing extraction. Exists solely so legacy
    // stub fixtures can run without wrapping in a zip; the default
    // production behavior rejects a non-ZIP staged file.
    bool allow_nonzip_stub_package_for_tests = false;
    // Bounds / timeouts
    std::int64_t max_feed_bytes = std::int64_t{1} << 20;
    int http_timeout_ms = 5000;
    DWORD health_timeout_ms = 10000;
    std::wstring user_agent = L"MyDM Updater/1.0";
};
// VACUUM INTO sql with the backup path single-quoted and ''-escaped.
inline std::string vacuum_into_sql(const std::wstring& backup_db_path) {
    std::string path = wide_to_utf8(backup_db_path);
    std::string escaped;
    for (char c : path) {
        if (c == '\'') escaped += "''";
        else escaped.push_back(c);
    }
    return "VACUUM INTO '" + escaped + "';";
}

enum class ServiceReason {
    none, completed, no_update, invalid_config, feed_unreachable,
    feed_rejected, plan_refused, download_failed, size_mismatch,
    hash_mismatch, signature_rejected, verification_failed, backup_failed,
    app_not_exited, elevation_refused, install_failed,
    health_failed, health_failed_rolled_back, rollback_failed,
    rollback_refused, extract_failed,
};
inline const char* to_string(ServiceReason r) {
    switch (r) {
        case ServiceReason::none: return "none";
        case ServiceReason::completed: return "completed";
        case ServiceReason::no_update: return "no_update";
        case ServiceReason::invalid_config: return "invalid_config";
        case ServiceReason::feed_unreachable: return "feed_unreachable";
        case ServiceReason::feed_rejected: return "feed_rejected";
        case ServiceReason::plan_refused: return "plan_refused";
        case ServiceReason::download_failed: return "download_failed";
        case ServiceReason::size_mismatch: return "size_mismatch";
        case ServiceReason::hash_mismatch: return "hash_mismatch";
        case ServiceReason::signature_rejected: return "signature_rejected";
        case ServiceReason::verification_failed: return "verification_failed";
        case ServiceReason::backup_failed: return "backup_failed";
        case ServiceReason::app_not_exited: return "app_not_exited";
        case ServiceReason::elevation_refused: return "elevation_refused";
        case ServiceReason::install_failed: return "install_failed";
        case ServiceReason::health_failed: return "health_failed";
        case ServiceReason::health_failed_rolled_back:
            return "health_failed_rolled_back";
        case ServiceReason::rollback_failed: return "rollback_failed";
        case ServiceReason::rollback_refused: return "rollback_refused";
        case ServiceReason::extract_failed: return "extract_failed";
    }
    return "unknown";
}
struct ServiceResult {
    Stage stage = Stage::idle;
    ServiceReason reason = ServiceReason::invalid_config;
    std::string detail; // machine-readable detail (e.g. missing fact token)
    DWORD win32_error = 0;
    int http_status = 0;
    // Feed / manifest / plan facts
    FeedFetchDecision feed;
    bool has_manifest = false;
    Manifest manifest;
    StagedPlan plan;
    bool plan_evaluated = false;
    // Signature facts
    AuthenticodeFacts authenticode;
    WinTrustVerdict wintrust;
    SignatureVerification signature_verification =
        SignatureVerification::not_checked;
    // Measured staged-file facts
    bool staged_exists = false;
    std::int64_t staged_size = 0;
    std::string staged_sha256;
    // Extracted-payload facts (production zip path; in stub-seam mode
    // extracted_payload_path aliases staged_path).
    bool extracted = false;
    bool nonzip_stub_used_for_tests = false;
    std::wstring extracted_payload_path;
    zip_extract::ZipEntry extracted_entry;
    zip_extract::ZipReject extract_reason = zip_extract::ZipReject::none;
    // Backups / install / health / rollback facts
    BackupMarkers backup; // actual markers after backup steps (or projected)
    bool elevation_required = true;
    bool wait_required = false;
    bool app_exited = false;
    bool installed = false;
    HealthCheckFacts health;
    HealthDecision health_decision;
    bool health_checked = false;
    RollbackPlan rollback_plan;
    bool rollback_plan_produced = false;
    bool rolled_back = false;
    StageEvent last_event = StageEvent::reset;
    // Resolved paths
    std::wstring staged_path;
    std::wstring backup_exe_path;
    std::wstring backup_db_path;
    std::wstring health_db_path;
};

// Health launch: spawn "<exe> --self-test <health_db>" via CreateProcessW,
// wait with timeout (TerminateProcess on timeout), then probe the db.
// Fills HealthCheckFacts; returns true when a launch was checked.
inline bool run_health_check(const std::wstring& exe_path,
                             const std::wstring& health_db_path,
                             DWORD timeout_ms,
                             const UpdateServiceConfig& config,
                             HealthCheckFacts& facts,
                             DWORD& exit_code_out) {
    facts = HealthCheckFacts{};
    exit_code_out = 0;
    std::wstring command = L"\"" + exe_path + L"\" --self-test \"" +
                           health_db_path + L"\"";
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    // The exe path is quoted in the command line; lpApplicationName stays
    // null so CreateProcess parses it. Working directory: exe's directory.
    std::vector<wchar_t> mutable_command(command.begin(), command.end());
    mutable_command.push_back(L'\0');
    std::wstring work_dir = parent_dir_of(exe_path);
    BOOL launched = CreateProcessW(nullptr, mutable_command.data(), nullptr,
                                   nullptr, FALSE, 0, nullptr,
                                   work_dir.empty() ? nullptr : work_dir.c_str(),
                                   &startup, &process);
    facts.exe_launch_checked = true;
    if (!launched) {
        facts.exe_launched = false;
        facts.self_test_checked = true;
        facts.self_test_passed = false;
        return true;
    }
    facts.exe_launched = true;
    DWORD waited = WaitForSingleObject(process.hProcess, timeout_ms);
    facts.self_test_checked = true;
    if (waited == WAIT_OBJECT_0) {
        DWORD code = 0;
        GetExitCodeProcess(process.hProcess, &code);
        exit_code_out = code;
        facts.self_test_passed = (code == 0);
    } else {
        TerminateProcess(process.hProcess, 1);
        WaitForSingleObject(process.hProcess, 5000);
        facts.self_test_passed = false;
    }
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    facts.db_open_checked = true;
    if (config.db_probe_callback)
        facts.db_opens = config.db_probe_callback(config.db_probe_ctx,
                                                  health_db_path);
    else
        facts.db_opens = plain_db_file_probe(health_db_path);
    return true;
}

// ---------------------------------------------------------------------------
// Orchestration
// ---------------------------------------------------------------------------

inline std::wstring join_path_w(const std::wstring& dir,
                                const std::wstring& name);
inline ServiceResult rollback_after_failure(ServiceResult result,
                                            const UpdateServiceConfig& config,
                                            const StagedPlan& plan,
                                            Stage current_stage,
                                            bool health_failed,
                                            bool install_failed);

// The unsigned beta feed is restricted to regular files on a local disk.
// A network share or a reparse point must not opt into this policy.
inline bool local_beta_file(const std::wstring& path) {
    if (path.size() < 4 || path[1] != L':' ||
        (path[2] != L'\\' && path[2] != L'/') ||
        path.find(L':', 2) != std::wstring::npos) return false;
    std::wstring root = path.substr(0, 2) + L"\\";
    if (GetDriveTypeW(root.c_str()) != DRIVE_FIXED) return false;
    size_t pos = 3;
    for (;;) {
        size_t end = path.find_first_of(L"/\\", pos);
        DWORD attr = GetFileAttributesW(path.substr(0, end).c_str());
        if (attr == INVALID_FILE_ATTRIBUTES || (attr & FILE_ATTRIBUTE_REPARSE_POINT))
            return false;
        if (end == std::wstring::npos) return !(attr & FILE_ATTRIBUTE_DIRECTORY);
        pos = end + 1;
    }
}

inline FeedFetchFacts fetch_feed(const FeedSourceResolution& source,
                                 const UpdateServiceConfig& config) {
    FeedFetchFacts facts;
    if (source.kind == FeedSourceKind::local_file) {
        auto path = utf8_to_wide(source.location);
        facts.transport_ok = read_file_bounded(path, config.max_feed_bytes, facts.body);
        facts.local_beta_source = facts.transport_ok && config.expected_publisher.empty() &&
                                 local_beta_file(path);
        facts.http_status = facts.transport_ok ? 200 : 0;
        facts.content_type = "";
        return facts;
    }
    if (source.kind == FeedSourceKind::https_url) {
        std::string content_type;
        bool ok = winhttp_get_bounded(utf8_to_wide(source.location),
                                      config.user_agent, config.http_timeout_ms,
                                      config.max_feed_bytes, facts.body,
                                      facts.http_status, content_type);
        facts.transport_ok = ok;
        facts.content_type = content_type;
        return facts;
    }
    return facts; // invalid source: transport_ok stays false
}

inline ServiceResult fail_with(ServiceResult r, Stage stage,
                               ServiceReason reason,
                               const std::string& detail = "") {
    r.stage = stage;
    r.reason = reason;
    if (!detail.empty()) r.detail = detail;
    return r;
}

// Runs one full check-and-(maybe)-install cycle. Refuses early with zero
// side effects when the feed/manifest/preliminary plan refuses (a
// signature_not_verified-only preliminary refusal under a required
// signature is provisional: the real verdict is unknowable until the
// staged file exists, so in that one case the download proceeds and the
// FINAL plan is rebuilt with the measured verdict before any backup or
// install side effect; on refusal the staged file is deleted).
inline ServiceResult run_update_check(const UpdateServiceConfig& config) {
    ServiceResult result;
    auto refuse = [&](Stage stage, ServiceReason reason,
                      const std::string& detail = "") {
        return fail_with(result, stage, reason, detail);
    };
    if (config.current_exe_path.empty() || config.current_db_path.empty() ||
        config.staging_dir.empty() || config.backup_dir.empty() ||
        config.expected.current_version.empty()) {
        result.detail = "missing_config_path_or_version";
        return refuse(Stage::idle, ServiceReason::invalid_config);
    }
    // --- Feed resolution + fetch + pure classification -------------------
    FeedSourceResolution source;
    if (config.allow_insecure_localhost_http &&
        is_localhost_http_url(trim(config.configured_feed))) {
        source.kind = FeedSourceKind::https_url;
        source.reason = FeedSourceReject::none;
        source.location = trim(config.configured_feed);
        source.configured_used = true;
    } else {
        source = resolve_feed_source(config.configured_feed,
                                     config.local_app_data, config.home_dir);
    }
    if (source.kind == FeedSourceKind::invalid) {
        result.detail = "feed_source_invalid";
        return refuse(Stage::idle, ServiceReason::feed_rejected);
    }
    FeedFetchFacts fetch = fetch_feed(source, config);
    result.http_status = fetch.http_status;
    FeedFetchDecision feed = evaluate_feed_fetch(fetch, config.expected);
    result.feed = feed;
    if (!fetch.transport_ok) {
        if (source.kind == FeedSourceKind::local_file)
            result.detail = "local_feed_unreadable_or_oversized";
        return refuse(Stage::idle, ServiceReason::feed_unreachable);
    }
    if (!feed.has_manifest) {
        result.detail = "feed_not_a_manifest";
        return refuse(Stage::idle, ServiceReason::feed_rejected);
    }
    result.has_manifest = true;
    result.manifest = feed.manifest;
    const Manifest& manifest = result.manifest;
    if (feed.outcome == ManifestOutcome::no_update) {
        return refuse(Stage::idle, ServiceReason::no_update,
                      "same_version");
    }
    bool signature_provisional = false;
    if (!feed.accepted) {
        // Only signature_not_verified may proceed provisionally (see header
        // comment); every other manifest refusal is terminal, side-effect
        // free.
        if (feed.manifest_reason == RejectReason::signature_not_verified &&
            config.expected.signature_required)
            signature_provisional = true;
        else {
            result.detail = "manifest_rejected";
            return refuse(Stage::idle, ServiceReason::feed_rejected);
        }
    }
    // --- Projected backup markers from measured current-file facts -------
    BackupMarkers projected;
    projected.version = config.expected.current_version;
    projected.exe_known_good = config.current_exe_known_good;
    projected.db_known_good = config.current_db_known_good;
    {
        std::string exe_hash, db_hash;
        std::int64_t exe_size = 0, db_size = 0;
        bool exe_ok = sha256_file(config.current_exe_path, exe_hash, exe_size);
        bool db_ok = sha256_file(config.current_db_path, db_hash, db_size);
        projected.exe_present = exe_ok;
        projected.exe_sha256 = exe_hash;
        projected.exe_size = exe_size;
        projected.db_present = db_ok;
        projected.db_sha256 = db_hash;
        projected.db_size = db_size;
        if (!exe_ok || !db_ok) projected.exe_known_good = projected.db_known_good = false;
    }
    result.backup = projected;
    // --- Preliminary plan (zero side effects on refusal) -----------------
    StagedPlanInput plan_in;
    plan_in.manifest = manifest;
    plan_in.expected = config.expected;
    plan_in.current_version = config.expected.current_version;
    plan_in.signature_verification = SignatureVerification::not_checked;
    plan_in.backup = projected;
    plan_in.staging_dir = wide_to_utf8(config.staging_dir);
    StagedPlan prelim = build_staged_plan(plan_in);
    result.plan = prelim;
    result.plan_evaluated = true;
    std::wstring staging_path;
    if (prelim.allowed) {
        staging_path = utf8_to_wide(prelim.staging_path);
    } else if (signature_provisional &&
               prelim.reason == PlanRejectReason::manifest_rejected &&
               prelim.manifest_reason == RejectReason::signature_not_verified) {
        std::string derived = staged_package_path(plan_in.staging_dir, manifest);
        if (derived.empty()) {
            result.detail = "staging_path_underivable";
            return refuse(Stage::idle, ServiceReason::plan_refused);
        }
        staging_path = utf8_to_wide(derived);
    } else {
        result.detail = "preliminary_plan_refused";
        return refuse(Stage::idle, ServiceReason::plan_refused);
    }
    result.staged_path = staging_path;
    // --- Download to staging (streaming to "<staging>.part", then rename) -
    if (!ensure_directory(config.staging_dir) ||
        !ensure_directory(config.backup_dir)) {
        result.win32_error = GetLastError();
        return refuse(Stage::failed, ServiceReason::download_failed,
                      "cannot_create_staging_or_backup_dir");
    }
    std::wstring part_path = staging_path + L".part";
    delete_file_if_exists(part_path);
    bool downloaded = false;
    std::int64_t measured = 0;
    int download_status = 0;
    if (prelim.local_beta) {
        auto sibling = join_path_w(parent_dir_of(utf8_to_wide(source.location)),
                                   utf8_to_wide(manifest.package));
        downloaded = local_beta_file(sibling) &&
                     copy_file_bounded(sibling, part_path, manifest.size, measured);
    } else if (!config.local_package_path.empty()) {
        download_status = 200;
        downloaded = copy_file_bounded(config.local_package_path, part_path,
                                       manifest.size, measured);
    } else {
        std::string effective_url;
        if (config.allow_insecure_localhost_http &&
            !config.localhost_http_base.empty()) {
            std::string base = trim(config.localhost_http_base);
            while (!base.empty() && base.back() == '/') base.pop_back();
            effective_url = base + "/" + staged_package_name(manifest);
            if (!is_localhost_http_url(effective_url))
                effective_url.clear();
        } else {
            effective_url = manifest.download_url;
        }
        if (!effective_url.empty() &&
            (valid_https_url(effective_url) ||
             (config.allow_insecure_localhost_http &&
              is_localhost_http_url(effective_url)))) {
            downloaded = winhttp_download_to_file(
                utf8_to_wide(effective_url), config.user_agent,
                config.http_timeout_ms, manifest.size, part_path, measured,
                download_status);
            result.http_status = download_status;
        }
    }
    if (!downloaded ||
        !MoveFileExW(part_path.c_str(), staging_path.c_str(),
                     MOVEFILE_REPLACE_EXISTING | MOVEFILE_COPY_ALLOWED)) {
        result.win32_error = GetLastError();
        delete_file_if_exists(part_path);
        return refuse(Stage::failed, ServiceReason::download_failed);
    }
    // --- Measure staged file: size + BCrypt SHA-256 ----------------------
    std::string staged_hash;
    std::int64_t staged_size = 0;
    bool measured_hash_ok = sha256_file(staging_path, staged_hash, staged_size);
    result.staged_exists = measured_hash_ok;
    result.staged_size = staged_size;
    result.staged_sha256 = staged_hash;
    // --- Signature: real WinVerifyTrust, or the configured seam ----------
    AuthenticodeFacts auth;
    auth.expected_publisher = config.expected_publisher;
    auth.publisher_matches_expected = config.publisher_matches_expected;
    auth.manifest_sha256 = manifest.sha256;
    auth.measured_file_sha256 = staged_hash;
    if (config.signature_callback) {
        bool cb_ok = config.signature_callback(config.signature_ctx,
                                               staging_path, auth);
        if (!cb_ok) auth.checked = false;
    } else if (!prelim.local_beta) {
        auth = verify_authenticode_file(staging_path, manifest.sha256,
                                        staged_hash,
                                        config.expected_publisher,
                                        config.publisher_matches_expected);
    }
    WinTrustVerdict verdict = wintrust_verdict(auth);
    result.authenticode = auth;
    result.wintrust = verdict;
    result.signature_verification = verdict.verdict;
    // --- Pure staged verification (size/hash/signature vs manifest)------
    StagedPackage staged_facts;
    staged_facts.exists = measured_hash_ok;
    staged_facts.actual_size = staged_size;
    staged_facts.actual_sha256 = staged_hash;
    staged_facts.signature = verdict.verdict;
    StageDecision stage_decision = verify_staged(manifest, staged_facts,
                                                 config.expected);
    if (!stage_decision.allowed) {
        delete_file_if_exists(staging_path);
        ServiceReason reason = ServiceReason::verification_failed;
        if (stage_decision.reason == RejectReason::hash_mismatch)
            reason = ServiceReason::hash_mismatch;
        else if (stage_decision.reason == RejectReason::size_mismatch)
            reason = ServiceReason::size_mismatch;
        else if (stage_decision.reason == RejectReason::signature_failed ||
                 stage_decision.reason ==
                     RejectReason::signature_placeholder_key ||
                 stage_decision.reason ==
                     RejectReason::signature_not_verified ||
                 stage_decision.reason ==
                     RejectReason::signature_required_missing ||
                 stage_decision.reason ==
                     RejectReason::signature_untrusted_key)
            reason = ServiceReason::signature_rejected;
        return refuse(Stage::failed, reason, "verify_staged_refused");
    }
    // --- Final plan with the measured signature verdict ------------------
    plan_in.signature_verification = verdict.verdict;
    StagedPlan plan = build_staged_plan(plan_in);
    result.plan = plan;
    if (!plan.allowed) {
        delete_file_if_exists(staging_path);
        return refuse(Stage::failed, ServiceReason::plan_refused,
                      "final_plan_refused");
    }
    staging_path = utf8_to_wide(plan.staging_path);
    result.staged_path = staging_path;
    ExecutorChecklist checklist = build_executor_checklist(plan);
    if (!checklist.allowed) {
        delete_file_if_exists(staging_path);
        return refuse(Stage::failed, ServiceReason::plan_refused,
                      "executor_checklist_refused");
    }
    // --- Executor walk: download/verify/stage steps (already performed) --
    ExecutorState estate{Stage::idle, 0};
    {
        auto entered = next_stage(estate.stage, StageEvent::manifest_accepted);
        if (!entered) return refuse(Stage::failed,
                                    ServiceReason::verification_failed);
        estate.stage = *entered;
    }
    ExecutorFacts facts;
    facts.downloaded_bytes_measured = measured_hash_ok;
    facts.measured_size = staged_size;
    facts.hash_measured = measured_hash_ok;
    facts.measured_sha256 = staged_hash;
    facts.signature = verdict.verdict;
    facts.backup = projected;
    auto advance = [&](ExecutorAdvanceDecision& decision) {
        decision = advance_executor(checklist, estate, facts);
        if (decision.allowed) estate = decision.new_state;
        return decision.allowed;
    };
    for (size_t i = 0; i <= 4; ++i) { // download..stage_verified_package
        ExecutorAdvanceDecision decision;
        if (!advance(decision)) {
            delete_file_if_exists(staging_path);
            result.detail = decision.missing_fact;
            return refuse(Stage::failed, ServiceReason::verification_failed,
                          decision.missing_fact);
        }
    }
    // (estate.stage is now Stage::staged)
    // --- Extract payload from the verified staged ZIP ----------------------
    // Production: the staged file is a .zip; extract its unique payload
    // exe under explicit ZipLimits BEFORE any backup/rename side
    // effect. Any failure (including a non-ZIP staged file) deletes the
    // staged zip + partial payload and fails here. TEST-ONLY seam: with
    // allow_nonzip_stub_package_for_tests set, skip extraction and let
    // the legacy rename move the raw stub staged file directly.
    std::wstring payload_path = staging_path + L".extracted.exe";
    if (config.allow_nonzip_stub_package_for_tests) {
        result.nonzip_stub_used_for_tests = true;
        result.extracted = true;
        result.extracted_payload_path = staging_path;
    } else {
        zip_extract::ExtractOptions extract_opts;
        extract_opts.limits = config.zip_limits;
        extract_opts.decompress = config.decompress_callback;
        extract_opts.decompress_ctx = config.decompress_ctx;
        extract_opts.use_default_decompress = config.use_default_decompress;
        zip_extract::ZipEntry selected;
        zip_extract::ExtractResult er = zip_extract::extract_payload_to_file(
            staging_path, config.payload_exe_basename, payload_path,
            extract_opts, selected);
        result.extract_reason = er.reason;
        result.extracted_entry = selected;
        result.extracted_payload_path = payload_path; // attempted path
        if (!er.ok) {
            delete_file_if_exists(staging_path);
            delete_file_if_exists(payload_path);
            std::string d = "extract_failed:";
            d += zip_extract::to_string(er.reason);
            if (!er.entry.empty()) { d += ":"; d += er.entry; }
            return refuse(Stage::failed, ServiceReason::extract_failed, d);
        }
        result.extracted = true;
        result.extracted_payload_path = payload_path;
    }
    // --- Backups -----------------------------------------------------------
    result.backup_exe_path = utf8_to_wide(plan.backup_exe_filename);
    result.backup_db_path = utf8_to_wide(plan.backup_db_filename);
    {
        std::wstring dest = join_path_w(config.backup_dir,
                                        result.backup_exe_path);
        if (!ensure_parent_directory(dest) ||
            !CopyFileW(config.current_exe_path.c_str(), dest.c_str(), FALSE)) {
            result.win32_error = GetLastError();
            delete_file_if_exists(dest);
            return refuse(Stage::failed, ServiceReason::backup_failed,
                          "backup_exe_copy_failed");
        }
        result.backup_exe_path = dest;
        std::string hash;
        std::int64_t size = 0;
        if (!sha256_file(dest, hash, size)) {
            return refuse(Stage::failed, ServiceReason::backup_failed,
                          "backup_exe_measure_failed");
        }
        result.backup.exe_present = true;
        result.backup.exe_known_good = config.current_exe_known_good;
        result.backup.exe_sha256 = hash;
        result.backup.exe_size = size;
        facts.backup = result.backup;
        facts.backup_exe_marker_produced = true;
        ExecutorAdvanceDecision decision; // step 5: backup_current_exe
        if (!advance(decision)) {
            result.detail = decision.missing_fact;
            return refuse(Stage::staged, ServiceReason::backup_failed,
                          decision.missing_fact);
        }
    }
    {
        std::wstring dest = join_path_w(config.backup_dir,
                                        result.backup_db_path);
        bool backed_up = false;
        if (config.db_exec_callback) {
            if (ensure_parent_directory(dest)) {
                std::string sql = vacuum_into_sql(dest);
                backed_up = config.db_exec_callback(config.db_exec_ctx, sql);
            }
        } else if (config.db_file_copy_when_closed) {
            backed_up = ensure_parent_directory(dest) &&
                        CopyFileW(config.current_db_path.c_str(),
                                  dest.c_str(), FALSE) != 0;
        }
        if (!backed_up) {
            result.win32_error = GetLastError();
            delete_file_if_exists(dest);
            return refuse(Stage::failed, ServiceReason::backup_failed,
                          "backup_db_failed");
        }
        result.backup_db_path = dest;
        std::string hash;
        std::int64_t size = 0;
        if (!sha256_file(dest, hash, size)) {
            return refuse(Stage::failed, ServiceReason::backup_failed,
                          "backup_db_measure_failed");
        }
        result.backup.db_present = true;
        result.backup.db_known_good = config.current_db_known_good;
        result.backup.db_sha256 = hash;
        result.backup.db_size = size;
        facts.backup = result.backup;
        facts.backup_db_marker_produced = true;
        ExecutorAdvanceDecision decision; // step 6: backup_current_db
        if (!advance(decision)) {
            result.detail = decision.missing_fact;
            return refuse(Stage::staged, ServiceReason::backup_failed,
                          decision.missing_fact);
        }
    }
    // The parent returns at app_not_exited. The detached helper still
    // needs a non-empty --health-db argument for its post-swap self-test.
    result.health_db_path = config.health_db_path.empty()
        ? join_path_w(config.staging_dir, L"updater-health.sqlite3")
        : config.health_db_path;
    // (estate.stage is now Stage::backed_up)
    // --- Install gate: elevation/wait decision + app-exited fact ---------
    ElevationWaitInput wait_in;
    wait_in.install_dir_writable_checked = config.install_dir_writable_checked;
    wait_in.install_dir_writable = config.install_dir_writable;
    wait_in.running_exe_path = config.running_exe_path;
    wait_in.target_exe_path = wide_to_utf8(config.current_exe_path);
    wait_in.immediate_rename_requested = false; // wait first, never immediate
    ElevationWaitDecision wait_decision = elevation_wait_decision(wait_in);
    result.elevation_required = wait_decision.elevation_required;
    result.wait_required = wait_decision.wait_required;
    if (!wait_decision.allowed) {
        return refuse(estate.stage, ServiceReason::elevation_refused);
    }
    bool exited = false;
    if (config.process_exited_callback)
        exited = config.process_exited_callback(config.process_exited_ctx);
    else if (config.app_pid != 0)
        exited = wait_for_pid_exit(config.app_pid,
                                   config.app_exit_timeout_ms);
    else
        exited = config.app_exited;
    // With no identified running target and no wait, the rename cannot
    // overwrite a running image; exited is then the caller's fact as-is.
    result.app_exited = exited;
    facts.backup = result.backup;
    facts.app_exited = exited;
    facts.would_overwrite_running_exe =
        wait_decision.would_overwrite_running_exe && !exited;
    ExecutorAdvanceDecision install_decision;
    if (!advance(install_decision)) { // step 7: install_by_rename
        result.detail = install_decision.missing_fact;
        ServiceReason reason = ServiceReason::install_failed;
        if (install_decision.missing_fact == "app_exited_before_rename" ||
            install_decision.reason ==
                ExecutorAdvanceReject::would_overwrite_running_exe)
            reason = ServiceReason::app_not_exited;
        // Refused BEFORE any rename: stage stays backed_up.
        return refuse(estate.stage, reason, install_decision.missing_fact);
    }
    // --- Rename staged file into place ------------------------------------
    // Production renames the EXTRACTED payload; only the test-only stub
    // seam renames the staged file itself (extracted_payload_path then
    // aliases staging_path).
    if (!MoveFileExW(result.extracted_payload_path.c_str(),
                     config.current_exe_path.c_str(),
                     MOVEFILE_REPLACE_EXISTING | MOVEFILE_COPY_ALLOWED)) {
        result.win32_error = GetLastError();
        // installing -> failed, then attempt rollback below.
        auto failed_stage = next_stage(Stage::installing, StageEvent::failure);
        if (failed_stage) estate.stage = *failed_stage;
        result.installed = false;
        return rollback_after_failure(result, config, plan, estate.stage,
                                      /*health_failed=*/false,
                                      /*install_failed=*/true);
    }
    result.installed = true;
    facts.install_renamed = true;
    // (estate.stage is now Stage::health_check_pending)
    // --- Health check --------------------------------------------------------
    const auto& health_db = result.health_db_path;
    delete_file_if_exists(health_db);
    ensure_parent_directory(health_db);
    DWORD health_exit = 0;
    run_health_check(config.current_exe_path, health_db,
                     config.health_timeout_ms, config, result.health,
                     health_exit);
    result.health_checked = true;
    HealthDecision health_decision =
        health_check_decision(result.health, estate.stage);
    result.health_decision = health_decision;
    facts.health = result.health;
    ExecutorAdvanceDecision health_advance;
    if (advance(health_advance)) { // step 8: require_health_check
        return refuse(estate.stage, ServiceReason::completed);
    }
    // Health refused (by design advance refuses): failed -> rollback.
    auto failed_stage = next_stage(estate.stage, StageEvent::health_failed);
    if (failed_stage) estate.stage = *failed_stage;
    result.last_event = StageEvent::health_failed;
    return rollback_after_failure(result, config, plan, estate.stage,
                                  /*health_failed=*/true,
                                  /*install_failed=*/false);
}

// Join backup_dir + a plan-chosen bare/quoted filename (wide).
inline std::wstring join_path_w(const std::wstring& dir,
                                const std::wstring& name) {
    std::wstring base = dir;
    while (!base.empty() && (base.back() == L'/' || base.back() == L'\\'))
        base.pop_back();
    std::wstring leaf = name;
    while (!leaf.empty() && (leaf.front() == L'/' || leaf.front() == L'\\'))
        leaf.erase(leaf.begin());
    if (base.empty()) return leaf;
    if (leaf.empty()) return base;
    return base + L"\\" + leaf;
}

// Rollback execution after an install/health failure. Builds the pure
// rollback plan; when allowed, restores exe/db by copy, clears the staged
// candidate, and marks rolled_back. The staged candidate path passed to
// the plan is the original staging path (after a successful rename it no
// longer exists; clearing is then a no-op).
inline ServiceResult rollback_after_failure(ServiceResult result,
                                            const UpdateServiceConfig& config,
                                            const StagedPlan& plan,
                                            Stage /*current_stage*/,
                                            bool health_failed,
                                            bool install_failed) {
    RollbackPlanInput in;
    in.stage = Stage::failed;
    in.health_failed = health_failed;
    in.install_failed = install_failed;
    in.backup = result.backup;
    in.expected_previous_version = config.expected.current_version;
    in.attempted_version = plan.candidate_version;
    in.package_sha256 = plan.package_sha256;
    in.staged_candidate_path = plan.staging_path;
    RollbackPlan rollback = build_rollback_plan(in);
    result.rollback_plan = rollback;
    result.rollback_plan_produced = rollback.allowed;
    if (!rollback.allowed) {
        result.stage = Stage::failed;
        result.reason = ServiceReason::rollback_refused;
        return result;
    }
    auto restore = [&](const std::wstring& src_backup_filename,
                       const std::wstring& dest) {
        std::wstring src = join_path_w(config.backup_dir, src_backup_filename);
        return ensure_parent_directory(dest) &&
               CopyFileW(src.c_str(), dest.c_str(), FALSE) != 0;
    };
    // First restore step's completion event moves failed -> rolling_back;
    // validate it is legal, then perform the restores in plan order.
    auto rolling = next_stage(Stage::failed, StageEvent::rollback_started);
    if (!rolling) {
        result.stage = Stage::rollback_failed;
        result.reason = ServiceReason::rollback_failed;
        return result;
    }
    bool ok = restore(utf8_to_wide(rollback.backup_exe_filename),
                      config.current_exe_path) &&
              restore(utf8_to_wide(rollback.backup_db_filename),
                      config.current_db_path);
    if (ok) {
        std::wstring staged = utf8_to_wide(plan.staging_path);
        if (file_exists_w(staged)) delete_file_if_exists(staged);
        // Leftover extracted payload (if the rename never consumed it).
        std::wstring payload = staged + L".extracted.exe";
        if (file_exists_w(payload)) delete_file_if_exists(payload);
    }
    if (!ok) {
        result.win32_error = GetLastError();
        result.stage = Stage::rollback_failed;
        result.reason = ServiceReason::rollback_failed;
        return result;
    }
    auto done = next_stage(*rolling, StageEvent::rollback_succeeded);
    result.rolled_back = true;
    result.installed = false;
    result.stage = done.value_or(Stage::rolled_back);
    result.reason = health_failed ? ServiceReason::health_failed_rolled_back
                                  : ServiceReason::install_failed;
    if (health_failed) result.detail = "health_failed_then_rolled_back";
    return result;
}

} // namespace updater_service
