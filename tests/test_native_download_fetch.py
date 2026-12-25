"""Live tests for native/download_redirect.h (manual-redirect ranged fetch).

A local ThreadingHTTPServer pair serves redirect chains, range-aware bodies
and a range-ignoring 200 endpoint. A compiled C++ harness linking winhttp
calls download_redirect::fetch_download against them with a file sink in a
temp dir and prints a key=value report the tests assert on (outcome,
status, bytes, final URL, reset/checkpoint/reprobe counts). Bodies are
60 KB; every subprocess run is time-bounded.

allow_private_validation_skip is set by the harness for the 127.0.0.1
fixtures only. The initial-URL policy tests disable it; deterministic
mixed/empty answers use the header's test-only DNS resolver callback.
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TOTAL = 60000
START = 5000
END = START + 19999  # inclusive slice end the harness requests
BODY = (bytes(range(256)) * 300)[:TOTAL]
BODY_V2 = (bytes(range(255, -1, -1)) * 300)[:TOTAL]
ETAG = '"v1"'
ETAG_V2 = '"v2"'

HARNESS = r"""
#include "native/download_redirect.h"
#include <cstdio>
#include <iostream>
#include <string>
#include <vector>
using download_redirect::DownloadFetchRequest;
using download_redirect::FetchResult;
using download_redirect::ReprobeResult;

namespace {
std::wstring wide_of(const std::string& s) {
    return std::wstring(s.begin(), s.end());
}
std::wstring query_code(HINTERNET request, DWORD kind) {
    DWORD bytes = 0;
    WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX, nullptr,
                        &bytes, WINHTTP_NO_HEADER_INDEX);
    if (!bytes || bytes > 8192) return L"";
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX,
                             value.data(), &bytes, WINHTTP_NO_HEADER_INDEX))
        return L"";
    value.resize(wcslen(value.c_str()));
    return value;
}
// Mimics main.cpp probe_segment_source: a Range bytes=0-0 request (with
// WinHTTP automatic redirects left enabled, as in that probe), returning
// the total + selected validator of the representation actually served.
ReprobeResult probe_url(const std::wstring& url) {
    ReprobeResult out;
    URL_COMPONENTS parsed{};
    parsed.dwStructSize = sizeof(parsed);
    parsed.dwHostNameLength = DWORD(-1);
    parsed.dwUrlPathLength = DWORD(-1);
    parsed.dwExtraInfoLength = DWORD(-1);
    if (!WinHttpCrackUrl(url.c_str(), DWORD(url.size()), 0, &parsed))
        return out;
    std::wstring host(parsed.lpszHostName, parsed.dwHostNameLength);
    std::wstring path = parsed.dwUrlPathLength
        ? std::wstring(parsed.lpszUrlPath, parsed.dwUrlPathLength) : L"/";
    if (parsed.dwExtraInfoLength)
        path.append(parsed.lpszExtraInfo, parsed.dwExtraInfoLength);
    HINTERNET session = WinHttpOpen(L"DownloadFetchHarness/1.0",
        WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME,
        WINHTTP_NO_PROXY_BYPASS, 0);
    if (!session) return out;
    WinHttpSetTimeouts(session, 2000, 2000, 2000, 5000);
    HINTERNET connection = WinHttpConnect(session, host.c_str(), parsed.nPort, 0);
    HINTERNET request = nullptr;
    if (connection) {
        request = WinHttpOpenRequest(connection, L"GET", path.c_str(), nullptr,
            WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES,
            parsed.nScheme == INTERNET_SCHEME_HTTPS ? WINHTTP_FLAG_SECURE : 0);
    }
    bool ok = request &&
        WinHttpAddRequestHeaders(request, L"Range: bytes=0-0", DWORD(-1),
                                 WINHTTP_ADDREQ_FLAG_ADD) &&
        WinHttpSendRequest(request, WINHTTP_NO_ADDITIONAL_HEADERS, 0,
                           WINHTTP_NO_REQUEST_DATA, 0, 0, 0) &&
        WinHttpReceiveResponse(request, nullptr);
    if (ok) {
        DWORD status = 0, bytes = sizeof(status);
        ok = WinHttpQueryHeaders(request,
                WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                WINHTTP_HEADER_NAME_BY_INDEX, &status, &bytes,
                WINHTTP_NO_HEADER_INDEX) && status == 206;
        out.http_status = int(status);
        std::wstring content_range =
            query_code(request, WINHTTP_QUERY_CONTENT_RANGE);
        auto parsed_range = http_parity::parse_content_range(
            std::wstring_view(content_range));
        auto validator = http_parity::select_validator(
            std::wstring_view(query_code(request, WINHTTP_QUERY_ETAG)),
            std::wstring_view(
                query_code(request, WINHTTP_QUERY_LAST_MODIFIED)));
        if (ok && parsed_range && parsed_range->first == 0 &&
            parsed_range->last == 0 && validator) {
            out.ok = true;
            out.total = parsed_range->total;
            out.validator = validator.value;
        }
    }
    if (request) WinHttpCloseHandle(request);
    if (connection) WinHttpCloseHandle(connection);
    WinHttpCloseHandle(session);
    return out;
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 6) { std::cerr << "usage: mode base base2 file skip\n"; return 2; }
    const std::string mode = argv[1];
    const bool pinned = mode.rfind("pinned_", 0) == 0;
    const std::string scenario = pinned ? mode.substr(7) : mode;
    const std::string base = argv[2], base2 = argv[3], file_path = argv[4];
    const bool skip_private = std::string(argv[5]) == "1";

    std::string path;
    if (scenario == "preserve" || scenario == "manual_redirect") path = "/start302";
    else if (mode == "manual_cross") path = "/cross";
    else if (mode == "manual_direct" || mode == "manual_mismatch") path = "/final";
    else if (mode == "private_initial" || mode == "mixed_initial" ||
             mode == "empty_initial") path = "/final";
    else if (scenario == "bad_redirect") path = "/bad_redirect";
    else if (mode == "chain2") path = "/c1";
    else if (mode == "cross") path = "/cross";
    else if (mode == "validator_change") path = "/start302v2";
    else if (scenario == "ignore_range") path = "/start302ignore";
    else if (mode == "loop") path = "/loop";
    else if (scenario == "busy") path = "/busy";
    else if (scenario == "direct" || scenario == "proxy") path = "/final";
    else if (scenario == "rebind") path = "/ignore-range";
    else if (scenario == "wrong_range") path = "/wrong-range";
    else if (mode == "route_initial") path = "/final";
    else if (mode == "route_redirect") path = "/start302";
    else if (mode == "policy_ipv6") path = "/";
    else { std::cerr << "unknown mode\n"; return 2; }

    if (mode == "policy_ipv6") {
        // Pure policy: manual (user-entered) IPv6 loopback is allowed, a
        // mismatched answer is not, and browser-captured provenance still
        // rejects loopback through the public policy.
        std::cout << "manual_loopback=" << capture_parity::network_reject_name(
            download_redirect::detail::validate_manual_target(
                "http://[::1]:8080/file", {"::1"})) << "\n";
        std::cout << "manual_mismatch=" << capture_parity::network_reject_name(
            download_redirect::detail::validate_manual_target(
                "http://[::1]:8080/file", {"::2"})) << "\n";
        std::cout << "public_loopback=" << capture_parity::network_reject_name(
            capture_parity::validate_public_target(
                "http://[::1]:8080/file", {"::1"})) << "\n";
        return 0;
    }

    FILE* file = std::fopen(file_path.c_str(), "r+b");
    if (!file) { std::cerr << "cannot open sink file\n"; return 2; }

    std::size_t harness_resets = 0, harness_checkpoints = 0, harness_reprobes = 0;
    std::atomic<bool> stop{false};

    DownloadFetchRequest request;
    request.url = wide_of(base + path);
    if (mode == "mixed_initial" || mode == "empty_initial") {
        request.url = wide_of("http://public.example.test:12345" + path);
        request.resolve_host_for_testing = [&](const std::string& host, unsigned port) {
            if (host != "public.example.test" || port != 12345)
                return std::vector<std::string>{};
            return mode == "mixed_initial"
                ? std::vector<std::string>{"8.8.8.8", "127.0.0.1"}
                : std::vector<std::string>{};
        };
    }
    if (mode == "manual_mismatch") {
        request.resolve_host_for_testing = [](const std::string&, unsigned) {
            return std::vector<std::string>{"127.0.0.2"};
        };
    }
    request.range.start = 5000;
    request.range.end = 24999;
    request.range.known_total = 60000;
    request.range.ranged = true;
    request.range.has_saved_bytes = true;
    request.saved_validator = L"\"v1\"";
    request.headers = {{L"X-Captured", L"harness-secret"},
                       {L"Accept", L"application/octet-stream"}};
    request.user_agent = L"DownloadFetchHarness/1.0";
    request.access_type = pinned ? WINHTTP_ACCESS_TYPE_DEFAULT_PROXY
                                 : WINHTTP_ACCESS_TYPE_NO_PROXY;
    request.pinned_transport = pinned;
    int pinned_resolutions = 0;
    if (scenario == "rebind") {
        request.resolve_host_for_testing = [&](const std::string&, unsigned) {
            return ++pinned_resolutions == 1
                ? std::vector<std::string>{"127.0.0.1"}
                : std::vector<std::string>{"127.0.0.1", "not-an-ip"};
        };
    }
    request.configure_session = [](HINTERNET) { return true; };
    if (pinned) {
        request.proxy_route_direct = [&](HINTERNET, const std::wstring&) {
            return scenario != "proxy";
        };
    }
    if (mode == "route_initial" || mode == "route_redirect") {
        request.proxy_route_direct = [&](HINTERNET, const std::wstring& url) {
            return mode == "route_redirect" &&
                   url.find(L"/start302") != std::wstring::npos;
        };
    }
    request.stop = &stop;
    request.timeout_resolve_ms = 2000;
    request.timeout_connect_ms = 2000;
    request.timeout_send_ms = 2000;
    request.timeout_receive_ms = 5000;
    request.max_hops = mode == "loop" ? 3 : 10;
    request.allow_private_validation_skip = skip_private;
    request.allow_private_manual = mode == "manual_direct" ||
                                     mode == "manual_redirect" ||
                                     mode == "manual_cross" ||
                                     mode == "manual_mismatch" || pinned;
    request.checkpoint = [&](std::uint64_t) {
        ++harness_checkpoints;
        return true;
    };
    request.reset = [&](std::uint64_t& new_start) {
        ++harness_resets;
        if (file) std::fclose(file);
        FILE* truncated = std::fopen(file_path.c_str(), "wb");
        if (!truncated) return false;
        std::fclose(truncated);
        file = std::fopen(file_path.c_str(), "r+b");
        new_start = 0;
        return file != nullptr;
    };
    request.reprobe = [&](const std::wstring& url) {
        ++harness_reprobes;
        if (url.find(L"loop") != std::wstring::npos) {
            // Synthetic caller reprobe for the loop fixture: reporting the
            // same representation lets the helper exercise its own hop cap.
            ReprobeResult synthetic;
            synthetic.ok = true;
            synthetic.total = 60000;
            synthetic.validator = L"\"v1\"";
            return synthetic;
        }
        return probe_url(url);
    };
    if (mode == "direct") {
        request.file_sink = file; // exercise the FILE* sink path
    } else {
        request.sink = [&](const void* data, std::size_t size,
                           std::uint64_t offset) {
            return download_redirect::file_sink_write(file, data, size, offset);
        };
    }

    FetchResult result = download_redirect::fetch_download(request);
    if (file) std::fclose(file);

    auto narrow_text = [](const std::wstring& text) {
        return download_redirect::detail::narrow(text);
    };
    std::cout << "outcome=" << download_redirect::outcome_name(result.outcome) << "\n";
    std::cout << "status=" << result.http_status << "\n";
    std::cout << "bytes_written=" << result.bytes_written << "\n";
    std::cout << "sink_offset=" << result.sink_offset << "\n";
    std::cout << "total=" << result.total << "\n";
    std::cout << "validator=" << narrow_text(result.validator) << "\n";
    std::cout << "final_url=" << narrow_text(result.final_url) << "\n";
    std::cout << "redirects=" << result.redirect_count << "\n";
    std::cout << "reject_reason=" << result.reject_reason << "\n";
    std::cout << "network_reject="
              << capture_parity::network_reject_name(result.network_reject) << "\n";
    std::cout << "retry_after=" << narrow_text(result.retry_after) << "\n";
    std::cout << "retry_after_seconds=" << result.retry_after_seconds << "\n";
    std::cout << "checkpoints=" << result.checkpoint_count << "\n";
    std::cout << "resets=" << result.reset_count << "\n";
    std::cout << "reprobes=" << result.reprobe_count << "\n";
    std::cout << "harness_resets=" << harness_resets << "\n";
    std::cout << "harness_checkpoints=" << harness_checkpoints << "\n";
    std::cout << "harness_reprobes=" << harness_reprobes << "\n";
    std::cout << "pinned_resolutions=" << pinned_resolutions << "\n";
    return 0;
}
"""


UNPINNED_GUARD = r"""
#include "native/download_redirect.h"
#include <cstdio>
int main() {
    download_redirect::DownloadFetchRequest request;
    request.url = L"http://127.0.0.1:1/file";
    request.file_sink = stdout; // never written: the guard rejects first
    request.pinned_transport = false;
    auto result = download_redirect::fetch_download(request);
    std::printf("outcome=%s\nreject_reason=%s\n",
                download_redirect::outcome_name(result.outcome),
                result.reject_reason.c_str());
    request.pinned_transport = true;
    request.allow_private_manual = true;
    request.access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    request.resolve_host_for_testing = [](const std::string&, unsigned) {
        std::abort(); // no route attestation: fail before DNS or network
        return std::vector<std::string>{};
    };
    auto no_route = download_redirect::fetch_download(request);
    if (no_route.outcome != download_redirect::FetchOutcome::rejected ||
        no_route.reject_reason != "unsupported_proxy_route") return 1;
    return 0;
}
"""


def _parse_kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):  # WinHTTP aborts kept-alive sockets
        pass


class FetchHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _record(self):
        self.server.requests.append({
            "port": self.server.server_port,
            "path": self.path,
            "range": self.headers.get("Range"),
            "if_range": self.headers.get("If-Range"),
            "x_captured": self.headers.get("X-Captured"),
            "user_agent": self.headers.get("User-Agent"),
        })

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve(self, body, etag, honor_range=True):
        rng = self.headers.get("Range")
        if honor_range and rng:
            head, _, spec = rng.partition("=")
            start_s, _, end_s = spec.partition("-")
            try:
                start = int(start_s)
                end = int(end_s) if end_s else len(body) - 1
            except ValueError:
                start, end = 0, len(body) - 1
            end = min(end, len(body) - 1)
            if start == 0 and end == 0:
                # Shape of the harness probe (Range bytes=0-0).
                data = body[:1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(body)}")
                self.send_header("Content-Length", "1")
                self.send_header("ETag", etag)
                self.end_headers()
                self.wfile.write(data)
                return
            if_range_value = self.headers.get("If-Range")
            if if_range_value:
                if if_range_value != etag:
                    self._full(body, etag)
                    return
            if start >= len(body):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(body)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = body[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("ETag", etag)
            self.end_headers()
            self.wfile.write(data)
            return
        self._full(body, etag)

    def _full(self, body, etag):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._record()
        path = self.path.split("?", 1)[0]
        other_port = self.server.other_port
        if path == "/loop":
            self._redirect("/loop")
        elif path == "/c1":
            self._redirect("/c2")
        elif path == "/c2":
            self._redirect("/final")
        elif path == "/start302":
            self._redirect("/final")
        elif path == "/bad_redirect":
            self._redirect("file:///private-target")
        elif path == "/start302v2":
            self._redirect("/final-v2")
        elif path == "/start302ignore":
            self._redirect("/ignore-range")
        elif path == "/cross":
            self._redirect(f"http://127.0.0.1:{other_port}/final2")
        elif path == "/final" or path == "/final2":
            self._serve(BODY, ETAG)
        elif path == "/final-v2":
            self._serve(BODY_V2, ETAG_V2)
        elif path == "/ignore-range":
            # Honours the 0-0 probe shape, ignores every real range with 200.
            if self.headers.get("Range") == "bytes=0-0":
                self._serve(BODY, ETAG)
            else:
                self._full(BODY, ETAG)
        elif path == "/wrong-range":
            data = BODY[:END - START + 1]
            self.send_response(206)
            self.send_header("Content-Range",
                             f"bytes 0-{len(data) - 1}/{len(BODY)}")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("ETag", ETAG)
            self.end_headers()
            self.wfile.write(data)
        elif path == "/busy":
            self.send_response(503)
            self.send_header("Retry-After", "7")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


class NativeDownloadFetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig or sys.platform != "win32":
            raise unittest.SkipTest("zig + Windows WinHTTP required")
        cls.server1 = QuietServer(("127.0.0.1", 0), FetchHandler)
        cls.server1.requests = []
        cls.server2 = QuietServer(("127.0.0.1", 0), FetchHandler)
        cls.server2.requests = []
        cls.server1.other_port = cls.server2.server_port
        cls.server2.other_port = cls.server1.server_port
        cls.threads = []
        for server in (cls.server1, cls.server2):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            cls.threads.append(thread)
        cls.base1 = f"http://127.0.0.1:{cls.server1.server_port}"
        cls.base2 = f"http://127.0.0.1:{cls.server2.server_port}"

        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-download-fetch-",
            dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "download_fetch_harness.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "download_fetch_harness.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT),
                 "-DMYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY",
                 str(source), "-o", str(cls.exe), "-lwinhttp", "-lws2_32",
                 "-lsecur32", "-lcrypt32"],
                capture_output=True, text=True, timeout=360,
                cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
            guard_source = pathlib.Path(cls.temp.name) / "unpinned_guard.cpp"
            guard_source.write_text(UNPINNED_GUARD, encoding="utf-8")
            cls.guard_exe = pathlib.Path(cls.temp.name) / "unpinned_guard.exe"
            run = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT),
                 str(guard_source), "-o", str(cls.guard_exe),
                 "-lwinhttp", "-lws2_32", "-lsecur32", "-lcrypt32"],
                capture_output=True, text=True, timeout=360,
                cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
        except BaseException:
            cls.server1.shutdown(); cls.server2.shutdown()
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.server1.shutdown(); cls.server2.shutdown()
        cls.server1.server_close(); cls.server2.server_close()
        cls.temp.cleanup()

    def run_mode(self, mode, skip_private=True):
        self.server1.requests.clear()
        self.server2.requests.clear()
        target = pathlib.Path(self.temp.name) / f"{mode}.bin"
        target.write_bytes(BODY[:START])  # committed prefix
        run = subprocess.run(
            [str(self.exe), mode, self.base1, self.base2, str(target),
             "1" if skip_private else "0"],
            capture_output=True, text=True, timeout=30, cwd=self.temp.name)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return _parse_kv(run.stdout), target.read_bytes()

    def requests_to(self, server, path):
        return [r for r in server.requests if r["path"].split("?")[0] == path]

    def test_same_origin_redirect_preserves_and_resumes_slice(self):
        kv, data = self.run_mode("preserve")
        self.assertEqual(kv["outcome"], "complete")
        self.assertEqual(kv["status"], "206")
        self.assertEqual(int(kv["bytes_written"]), END - START + 1)
        self.assertEqual(int(kv["total"]), TOTAL)
        self.assertEqual(int(kv["redirects"]), 1)
        self.assertEqual(int(kv["resets"]), 0)
        self.assertGreaterEqual(int(kv["checkpoints"]), 1)
        self.assertGreaterEqual(int(kv["reprobes"]), 1)
        self.assertTrue(kv["final_url"].endswith("/final"))
        self.assertEqual(kv["validator"], ETAG)
        self.assertEqual(data, BODY[:END + 1])
        final_hits = self.requests_to(self.server1, "/final")
        # The (non-probe) ranged request to the target carried If-Range.
        ranged = [r for r in final_hits if r["range"] not in (None, "bytes=0-0")]
        self.assertTrue(ranged)
        self.assertEqual(ranged[-1]["range"], f"bytes={START}-{END}")
        self.assertEqual(ranged[-1]["if_range"], ETAG)

    def test_proxy_route_refusal_precedes_initial_connect_and_redirect_connect(self):
        kv, data = self.run_mode("route_initial")
        self.assertEqual(kv["outcome"], "rejected")
        self.assertEqual(kv["reject_reason"], "unsupported_proxy_route")
        self.assertEqual(self.server1.requests, [])
        self.assertEqual(data, BODY[:START])
        kv, data = self.run_mode("route_redirect")
        self.assertEqual(kv["outcome"], "rejected")
        self.assertEqual(kv["reject_reason"], "unsupported_proxy_route")
        self.assertEqual(int(kv["bytes_written"]), 0)
        self.assertTrue(self.requests_to(self.server1, "/start302"))
        self.assertFalse(self.requests_to(self.server1, "/final"))
        self.assertEqual(data, BODY[:START])

    def test_two_hop_chain_preserves(self):
        kv, data = self.run_mode("chain2")
        self.assertEqual(kv["outcome"], "complete")
        self.assertEqual(int(kv["redirects"]), 2)
        self.assertEqual(int(kv["resets"]), 0)
        self.assertTrue(kv["final_url"].endswith("/final"))
        self.assertEqual(data, BODY[:END + 1])

    def test_cross_port_redirect_drops_captured_headers(self):
        kv, data = self.run_mode("cross")
        self.assertEqual(kv["outcome"], "complete")
        self.assertEqual(int(kv["redirects"]), 1)
        self.assertEqual(int(kv["resets"]), 0)
        self.assertEqual(data, BODY[:END + 1])
        first_hops = self.requests_to(self.server1, "/cross")
        self.assertTrue(first_hops)
        self.assertEqual(first_hops[-1]["x_captured"], "harness-secret")
        final_hits = self.requests_to(self.server2, "/final2")
        ranged = [r for r in final_hits if r["range"] not in (None, "bytes=0-0")]
        self.assertTrue(ranged)
        self.assertIsNone(ranged[-1]["x_captured"])  # dropped cross-origin
        self.assertEqual(ranged[-1]["if_range"], ETAG)  # preserved content

    def test_validator_change_on_reprobe_resets_and_fetches_full(self):
        kv, data = self.run_mode("validator_change")
        self.assertEqual(kv["outcome"], "complete")
        self.assertEqual(kv["status"], "200")
        self.assertEqual(int(kv["bytes_written"]), TOTAL)
        self.assertEqual(int(kv["resets"]), 1)
        self.assertEqual(int(kv["harness_resets"]), 1)
        self.assertEqual(kv["validator"], ETAG_V2)
        self.assertEqual(data, BODY_V2)

    def test_range_ignoring_200_after_redirect_asks_to_restart(self):
        kv, data = self.run_mode("ignore_range")
        # A 200 to Range is retried, then requires approval instead of
        # automatically truncating the partial; nothing was reset or written.
        self.assertEqual(kv["outcome"], "restart_required")
        self.assertEqual(kv["reject_reason"], "resume_unsupported")
        self.assertEqual(int(kv["resets"]), 0)
        self.assertEqual(int(kv["bytes_written"]), 0)
        self.assertTrue(kv["final_url"].endswith("/ignore-range"))
        self.assertEqual(data, BODY[:START])
        hits = [r for r in self.requests_to(self.server1, "/ignore-range")
                if r["range"] not in (None, "bytes=0-0")]
        self.assertGreaterEqual(len(hits), 2)
        self.assertEqual(hits[0]["if_range"], ETAG)
        self.assertIsNone(hits[1]["if_range"])

    def test_redirect_loop_is_rejected_without_writes(self):
        kv, data = self.run_mode("loop")
        self.assertEqual(kv["outcome"], "rejected")
        self.assertIn("too_many_redirects", kv["reject_reason"])
        self.assertEqual(int(kv["bytes_written"]), 0)
        self.assertEqual(int(kv["resets"]), 0)
        self.assertEqual(data, BODY[:START])

    def test_initial_private_and_complete_dns_answer_rejected_before_origin(self):
        for mode, reason in (("private_initial", "non_public_dns"),
                             ("mixed_initial", "mixed_dns"),
                             ("empty_initial", "empty_dns")):
            with self.subTest(mode=mode):
                kv, data = self.run_mode(mode, skip_private=False)
                self.assertEqual(kv["outcome"], "rejected")
                self.assertEqual(kv["reject_reason"], reason)
                self.assertEqual(kv["network_reject"], reason)
                self.assertEqual(kv["status"], "0")
                self.assertEqual(int(kv["bytes_written"]), 0)
                self.assertEqual(int(kv["checkpoints"]), 0)
                self.assertEqual(int(kv["reprobes"]), 0)
                self.assertEqual(data, BODY[:START])
                self.assertFalse(self.server1.requests)
                self.assertFalse(self.server2.requests)

    def test_manual_private_initial_and_redirects_preserve_range_safety(self):
        for mode, redirects in (("manual_direct", 0),
                                ("manual_redirect", 1),
                                ("manual_cross", 1)):
            with self.subTest(mode=mode):
                kv, data = self.run_mode(mode, skip_private=False)
                self.assertEqual(kv["outcome"], "complete", kv)
                self.assertEqual(int(kv["redirects"]), redirects)
                self.assertEqual(data, BODY[:END + 1])
                self.assertEqual(kv["validator"], ETAG)
        # Captured/unknown provenance never uses this flag: loopback remains
        # forbidden even though the same explicit manual URL was accepted.
        kv, data = self.run_mode("private_initial", skip_private=False)
        self.assertEqual(kv["outcome"], "rejected")
        self.assertEqual(kv["network_reject"], "non_public_dns")
        self.assertEqual(data, BODY[:START])

    def test_manual_ip_literal_must_match_the_validated_dns_answer(self):
        kv, data = self.run_mode("manual_mismatch", skip_private=False)
        self.assertEqual(kv["outcome"], "rejected")
        self.assertEqual(kv["network_reject"], "dns_address_mismatch")
        self.assertEqual(data, BODY[:START])
        self.assertEqual(self.server1.requests, [])

    def test_test_only_private_bypass_still_rejects_invalid_redirect(self):
        kv, data = self.run_mode("bad_redirect")
        self.assertEqual(kv["outcome"], "rejected")
        self.assertEqual(kv["reject_reason"], "non_http_scheme")
        self.assertEqual(kv["network_reject"], "non_http_scheme")
        self.assertEqual(int(kv["bytes_written"]), 0)
        self.assertEqual(int(kv["redirects"]), 0)
        self.assertEqual(int(kv["checkpoints"]), 1)
        self.assertEqual(int(kv["reprobes"]), 0)
        self.assertEqual(data, BODY[:START])
        self.assertEqual(len(self.server1.requests), 1)
        self.assertFalse(self.server2.requests)

    def test_direct_206_file_sink(self):
        kv, data = self.run_mode("direct")
        self.assertEqual(kv["outcome"], "complete")
        self.assertEqual(int(kv["redirects"]), 0)
        self.assertEqual(int(kv["resets"]), 0)
        self.assertEqual(int(kv["checkpoints"]), 0)
        self.assertEqual(data, BODY[:END + 1])

    def test_retryable_status_returns_retry_after_without_sleeping(self):
        kv, data = self.run_mode("busy")
        self.assertEqual(kv["outcome"], "retryable")
        self.assertEqual(kv["status"], "503")
        self.assertEqual(kv["retry_after"], "7")
        self.assertEqual(float(kv["retry_after_seconds"]), 7.0)
        self.assertEqual(int(kv["bytes_written"]), 0)
        self.assertEqual(data, BODY[:START])

    def test_pinned_stream_range_redirect_reset_and_refusals(self):
        for mode, expected, contents in (
            ("pinned_direct", "complete", BODY[:END + 1]),
            ("pinned_preserve", "complete", BODY[:END + 1]),
            ("pinned_ignore_range", "restart_required", BODY[:START]),
            ("pinned_bad_redirect", "rejected", BODY[:START]),
            ("pinned_busy", "retryable", BODY[:START]),
            ("pinned_proxy", "rejected", BODY[:START]),
            ("pinned_rebind", "rejected", BODY[:START]),
            ("pinned_wrong_range", "protocol_error", BODY[:START]),
        ):
            with self.subTest(mode=mode):
                kv, data = self.run_mode(mode, skip_private=False)
                self.assertEqual(kv["outcome"], expected, kv)
                self.assertEqual(data, contents)
                if mode == "pinned_preserve":
                    self.assertEqual(kv["redirects"], "1")
                    self.assertEqual(kv["checkpoints"], "1")
                if mode == "pinned_ignore_range":
                    self.assertEqual(kv["resets"], "0")
                if mode == "pinned_proxy":
                    self.assertEqual(self.server1.requests, [])
                if mode == "pinned_rebind":
                    self.assertEqual(kv["pinned_resolutions"], "2")
                    self.assertEqual(len(self.server1.requests), 1)
                    self.assertEqual(kv["network_reject"], "invalid_dns_address")
                if mode == "pinned_wrong_range":
                    self.assertEqual(kv["bytes_written"], "0")

    def test_header_contract(self):
        text = (ROOT / "native" / "download_redirect.h").read_text(encoding="utf-8")
        for required in ("WINHTTP_DISABLE_REDIRECTS", "resolve_redirect_target",
                         "validate_redirect_target", "assess_download_redirect",
                         "assess_response", "allow_private_validation_skip",
                         "FetchOutcome::retryable", "getaddrinfo",
                         "keep_range_if_range",
                         "MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY"):
            self.assertIn(required, text)
        # No Store/App knowledge in the helper by contract.
        self.assertNotIn("Store::", text.replace("Store::checkpoint", ""))
        self.assertNotIn("struct Row", text)

    def test_ipv6_manual_loopback_policy(self):
        kv, _ = self.run_mode("policy_ipv6")
        self.assertEqual(kv["manual_loopback"], "none", kv)
        self.assertEqual(kv["manual_mismatch"], "dns_address_mismatch", kv)
        self.assertEqual(kv["public_loopback"], "non_public_dns", kv)

    def test_unpinned_transport_is_compile_time_quarantined(self):
        # This guard binary is built WITHOUT the legacy macro, like the
        # production exe: an unpinned request must be rejected before any
        # socket/WinHTTP connection is attempted.
        run = subprocess.run([str(self.guard_exe)], capture_output=True,
                             text=True, timeout=30, cwd=self.temp.name)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        fields = _parse_kv(run.stdout)
        self.assertEqual(fields["outcome"], "rejected")
        self.assertEqual(fields["reject_reason"],
                         "unpinned_transport_not_permitted")


if __name__ == "__main__":
    unittest.main()
