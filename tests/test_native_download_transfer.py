"""Simulated multi-worker tests for the transfer adapter in
native/download_redirect.h (fetch_for_segment / fetch_for_single_stream).

A compiled C++ harness runs real fetch_download attempts from multiple
threads against a local redirecting server, wired through
download_redirect::fetch_for_segment with one shared ResetBarrier --
the same shape the native/main.cpp splice will use:

* multi:  two peer workers stream the OLD representation (/final-slow,
  dripped slowly) while a third worker follows /start302v2, reprobes a
  changed validator, and restart_zero-resets. Proves peers stop sinking
  before the truncate (in-flight count == resetting worker alone at
  truncate time), no old-generation sink lands after the truncate, the
  reset executes exactly once, peers reload and resume the NEW
  representation as preserve, and the final file is exactly BODY_V2
  (any leaked old byte would differ).
* barrier: pure ResetBarrier threads (no HTTP) prove the same quiesce
  invariant deterministically.
* preserve: same-validator redirect keeps the checkpoint offset
  (first checkpoint == segment current) and writes zero resets.
* busy: a 503 surfaces through the adapter as retryable with the raw
  Retry-After header for the caller's retry_delay.

Per-worker file handles + a shared segment table mirror transfer_segment;
after a reset abort the harness reloads segment current + validator from
the table (the splice's reload step) and retries via the redirecting URL.
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TOTAL = 60000
BODY_V1 = (bytes(range(256)) * 300)[:TOTAL]
BODY_V2 = (bytes(range(255, -1, -1)) * 300)[:TOTAL]
ETAG_V1 = '"v1"'
ETAG_V2 = '"v2"'

HARNESS = r"""
#include "native/download_redirect.h"
#include <chrono>
#include <cstdio>
#include <iostream>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>
using namespace download_redirect;

namespace {
std::wstring wide_of(const std::string& s) {
    return std::wstring(s.begin(), s.end());
}
std::string narrow_of(const std::wstring& s) {
    return download_redirect::detail::narrow(s);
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
// Same auto-following 0-0 probe shape as probe_segment_source.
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
    HINTERNET session = WinHttpOpen(L"TransferHarness/1.0",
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
        auto parsed_range = http_parity::parse_content_range(
            std::wstring_view(query_code(request, WINHTTP_QUERY_CONTENT_RANGE)));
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

std::atomic<bool> g_stop{false};

struct Shared {
    std::mutex mutex;
    std::vector<std::uint64_t> starts;
    std::vector<std::uint64_t> ends;
    std::vector<std::uint64_t> currents;
    std::wstring validator = L"\"v1\"";
    std::uint64_t total = 60000;
    std::string file_path;
    ResetBarrier barrier;
    std::atomic<long long> seq{0};
    std::atomic<long long> truncate_seq{0};
    std::atomic<std::uint64_t> truncate_generation{0};
    std::atomic<int> resets{0};
    std::atomic<int> violations{0};
    std::vector<std::pair<std::uint64_t, long long>> sink_events; // (gen, seq)
    long long old_writes_after_truncate() {
        std::lock_guard<std::mutex> lock(mutex);
        long long bad = 0;
        for (auto& [gen, s] : sink_events)
            if (gen < truncate_generation.load() && s > truncate_seq.load())
                ++bad;
        return bad;
    }
};

struct Worker {
    int idx = 0;
    Shared* shared = nullptr;
    FILE* file = nullptr;
    std::vector<std::uint64_t> checkpoints;
    int reset_aborts = 0;
    int resets_done = 0;
    std::vector<std::string> attempts;
    std::string outcome = "unset";
    std::string retry_after;
    double retry_after_seconds = 0;
    std::uint64_t fetch_bytes = 0;
};

void run_worker(Worker& w, const std::string& entry,
                const std::string& retry_entry) {
    Shared& sh = *w.shared;
    w.file = std::fopen(sh.file_path.c_str(), "r+b");
    if (!w.file) { w.outcome = "error"; return; }
    std::string url = entry;
    for (int attempt = 0; attempt < 30; ++attempt) {
        const std::uint64_t expected_gen = sh.barrier.generation();
        std::uint64_t current = 0, start = 0, end = 0, total = 0;
        std::wstring validator;
        {
            std::lock_guard<std::mutex> lock(sh.mutex);
            start = sh.starts[size_t(w.idx)];
            end = sh.ends[size_t(w.idx)];
            current = sh.currents[size_t(w.idx)];
            total = sh.total;
            validator = sh.validator; // reload step (post-reset safe state)
        }
        SegmentTransferRequest req;
        req.url = wide_of(url);
        req.segment_start = start;
        req.segment_current = current;
        req.segment_end = end;
        req.known_total = total;
        req.has_saved_bytes = true;
        req.saved_validator = validator;
        req.user_agent = L"TransferHarness/1.0";
        req.access_type = WINHTTP_ACCESS_TYPE_NO_PROXY;
        req.barrier = &sh.barrier;
        req.expected_barrier_generation = expected_gen;
        req.barrier_timeout_ms = 30000;
        req.allow_private_validation_skip = true;
        req.timeout_resolve_ms = 2000;
        req.timeout_connect_ms = 2000;
        req.timeout_send_ms = 2000;
        req.timeout_receive_ms = 5000;
        req.callbacks.stop = &g_stop;
        req.callbacks.configure_session = [](HINTERNET) { return true; };
        req.callbacks.acquire = [](std::size_t) {
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
            return true;
        };
        req.callbacks.sink = [&w, &sh](const void* data, std::size_t size,
                                       std::uint64_t offset) {
            const std::uint64_t gen = sh.barrier.generation();
            const long long s = ++sh.seq;
            {
                std::lock_guard<std::mutex> lock(sh.mutex);
                sh.sink_events.emplace_back(gen, s);
                sh.currents[size_t(w.idx)] = offset + size;
            }
            return file_sink_write(w.file, data, size, offset);
        };
        req.callbacks.checkpoint = [&w, &sh](std::uint64_t offset) {
            w.checkpoints.push_back(offset);
            std::lock_guard<std::mutex> lock(sh.mutex);
            sh.currents[size_t(w.idx)] = offset;
            if (w.file) std::fflush(w.file);
            return true;
        };
        req.callbacks.reset_ex = [&w, &sh](std::uint64_t& new_start,
                                           const ReprobeResult& hint,
                                           bool have_hint) {
            if (sh.barrier.in_flight() != 1) ++sh.violations;
            sh.truncate_seq = ++sh.seq;
            sh.truncate_generation = sh.barrier.generation();
            const std::uint64_t tot =
                (have_hint && hint.total) ? hint.total : sh.total;
            if (w.file) std::fclose(w.file);
            FILE* truncated = std::fopen(sh.file_path.c_str(), "wb");
            if (!truncated) return false;
            if (tot > 0) {
                if (_fseeki64(truncated, static_cast<__int64>(tot - 1),
                              SEEK_SET) != 0 ||
                    std::fputc(0, truncated) == EOF) {
                    std::fclose(truncated);
                    return false;
                }
            }
            std::fclose(truncated);
            w.file = std::fopen(sh.file_path.c_str(), "r+b");
            if (!w.file) return false;
            {
                std::lock_guard<std::mutex> lock(sh.mutex);
                for (std::size_t i = 0; i < sh.currents.size(); ++i)
                    sh.currents[i] = sh.starts[i];
                if (have_hint && !hint.validator.empty())
                    sh.validator = hint.validator;
                sh.total = tot;
            }
            ++sh.resets;
            ++w.resets_done;
            new_start = sh.starts[size_t(w.idx)];
            return true;
        };
        req.callbacks.reprobe = [](const std::wstring& u) {
            return probe_url(u);
        };

        TransferOutcome out = fetch_for_segment(req);
        w.attempts.push_back(std::string(outcome_name(out.fetch_outcome)) +
                             "/" + out.reason + " aborted=" +
                             (out.was_reset_aborted ? "1" : "0") +
                             " claimlost=" + (out.reset_claim_lost ? "1" : "0") +
                             " saved=" + narrow_of(validator));
        w.fetch_bytes = out.fetch.bytes_written;
        if (out.was_reset_aborted) {
            ++w.reset_aborts;
            if (!retry_entry.empty()) url = retry_entry;
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
            continue; // loop top reloads segment + validator from Shared
        }
        w.outcome = caller_outcome_name(out.outcome);
        w.retry_after = narrow_of(out.retry_after);
        w.retry_after_seconds = out.retry_after_seconds;
        break;
    }
    if (w.file) std::fclose(w.file);
    w.file = nullptr;
}

int run_barrier_mode() {
    ResetBarrier barrier;
    std::mutex mutex;
    std::atomic<long long> seq{0};
    long long truncate_seq = -1;
    std::uint64_t truncate_gen = 0;
    int violations = 0, resets = 0;
    std::vector<std::pair<std::uint64_t, long long>> writes; // (gen, seq)
    std::atomic<int> aborts{0}, new_writes{0}, done_workers{0};

    auto worker = [&] {
        auto guard = barrier.enter_worker();
        // Old-representation phase: check the generation every iteration.
        for (int i = 0; i < 600 && barrier.is_current(guard.token); ++i) {
            const long long s = ++seq;
            {
                std::lock_guard<std::mutex> lock(mutex);
                writes.emplace_back(barrier.generation(), s);
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }
        if (!barrier.is_current(guard.token)) ++aborts;
        guard.leave();
        // Retry phase: wait for the gate, re-enter at the new generation.
        if (!barrier.wait_until_accepting(nullptr, 10000)) return;
        auto guard2 = barrier.enter_worker();
        for (int i = 0; i < 5 && barrier.is_current(guard2.token); ++i) {
            ++new_writes;
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }
        guard2.leave();
        ++done_workers;
    };

    std::thread t1(worker), t2(worker);
    std::this_thread::sleep_for(std::chrono::milliseconds(150));
    {
        auto guard = barrier.enter_worker();
        const bool ok = barrier.run_reset(
            guard.token,
            [&] {
                if (barrier.in_flight() != 1) ++violations;
                truncate_seq = ++seq;
                truncate_gen = barrier.generation();
                ++resets;
                std::this_thread::sleep_for(std::chrono::milliseconds(30));
                return true;
            },
            nullptr, 10000);
        if (!ok) ++violations;
        guard.leave();
    }
    t1.join();
    t2.join();
    long long old_after = 0;
    for (auto& [gen, s] : writes)
        if (gen < truncate_gen && s > truncate_seq) ++old_after;
    std::cout << "resets=" << resets << "\n";
    std::cout << "violations=" << violations << "\n";
    std::cout << "old_writes_after_truncate=" << old_after << "\n";
    std::cout << "aborts=" << aborts.load() << "\n";
    std::cout << "new_writes=" << new_writes.load() << "\n";
    std::cout << "done_workers=" << done_workers.load() << "\n";
    return 0;
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 5) { std::cerr << "usage: mode base unused file\n"; return 2; }
    const std::string mode = argv[1];
    const std::string base = argv[2];
    const std::string file_path = argv[4];
    if (mode == "barrier") return run_barrier_mode();

    Shared sh;
    sh.file_path = file_path;
    std::vector<Worker> workers;
    if (mode == "multi") {
        sh.starts = {0, 20000, 40000};
        sh.ends = {19999, 39999, 59999};
        sh.currents = sh.starts;
        workers.resize(3);
        for (int i = 0; i < 3; ++i) { workers[size_t(i)].idx = i; workers[size_t(i)].shared = &sh; }
        std::thread p0([&] { run_worker(workers[0], base + "/final-slow", base + "/start302v2"); });
        std::thread p2([&] { run_worker(workers[2], base + "/final-slow", base + "/start302v2"); });
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
        std::thread resetter([&] { run_worker(workers[1], base + "/start302v2", base + "/start302v2"); });
        p0.join(); p2.join(); resetter.join();
    } else if (mode == "preserve") {
        sh.starts = {5000};
        sh.ends = {24999};
        sh.currents = {5000};
        workers.resize(1);
        workers[0].idx = 0; workers[0].shared = &sh;
        run_worker(workers[0], base + "/start302", "");
    } else if (mode == "busy") {
        sh.starts = {5000};
        sh.ends = {24999};
        sh.currents = {5000};
        workers.resize(1);
        workers[0].idx = 0; workers[0].shared = &sh;
        run_worker(workers[0], base + "/busy", "");
    } else {
        std::cerr << "unknown mode\n";
        return 2;
    }

    std::cout << "resets=" << sh.resets.load() << "\n";
    std::cout << "violations=" << sh.violations.load() << "\n";
    std::cout << "old_writes_after_truncate="
              << sh.old_writes_after_truncate() << "\n";
    for (auto& w : workers) {
        std::cout << "outcome_" << w.idx << "=" << w.outcome << "\n";
        std::cout << "aborts_" << w.idx << "=" << w.reset_aborts << "\n";
        std::cout << "ckpt0_" << w.idx << "="
                  << (w.checkpoints.empty() ? std::uint64_t{999999999}
                                            : w.checkpoints.front()) << "\n";
        std::cout << "checkpoints_" << w.idx << "=" << w.checkpoints.size() << "\n";
        std::cout << "bytes_" << w.idx << "=" << w.fetch_bytes << "\n";
        std::cout << "retry_after_" << w.idx << "=" << w.retry_after << "\n";
        std::cout << "retry_after_seconds_" << w.idx << "="
                  << w.retry_after_seconds << "\n";
        std::cout << "current_" << w.idx << "="
                  << sh.currents[size_t(w.idx)] << "\n";
        std::cout << "resets_done_" << w.idx << "=" << w.resets_done << "\n";
        std::cout << "attempts_" << w.idx << "=";
        for (std::size_t a = 0; a < w.attempts.size(); ++a)
            std::cout << (a ? " ; " : "") << w.attempts[a];
        std::cout << "\n";
    }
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

    def handle_error(self, request, client_address):
        pass


class TransferHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _slice(self, body, etag, slow=False):
        rng = self.headers.get("Range")
        if not rng:
            self._full(body, etag)
            return
        _, _, spec = rng.partition("=")
        start_s, _, end_s = spec.partition("-")
        try:
            start = int(start_s)
            end = int(end_s) if end_s else len(body) - 1
        except ValueError:
            start, end = 0, len(body) - 1
        end = min(end, len(body) - 1)
        data = body[start:end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("ETag", etag)
        self.end_headers()
        try:
            if slow:
                for off in range(0, len(data), 1024):
                    self.wfile.write(data[off:off + 1024])
                    self.wfile.flush()
                    time.sleep(0.02)
            else:
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # peer aborted mid-stream on purpose (reset quiesce)

    def _full(self, body, etag):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/start302":
            self._redirect("/final")
        elif path == "/start302v2":
            self._redirect("/final-v2")
        elif path == "/final":
            self._slice(BODY_V1, ETAG_V1)
        elif path == "/final-slow":
            self._slice(BODY_V1, ETAG_V1, slow=True)
        elif path == "/final-v2":
            self._slice(BODY_V2, ETAG_V2)
        elif path == "/busy":
            self.send_response(503)
            self.send_header("Retry-After", "7")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


class NativeDownloadTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig or sys.platform != "win32":
            raise unittest.SkipTest("zig + Windows WinHTTP required")
        cls.server = QuietServer(("127.0.0.1", 0), TransferHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-download-transfer-",
            dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "download_transfer_harness.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "download_transfer_harness.exe"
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
        except BaseException:
            cls.server.shutdown()
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.temp.cleanup()

    def run_mode(self, mode, initial):
        target = pathlib.Path(self.temp.name) / f"{mode}.bin"
        target.write_bytes(initial)
        run = subprocess.run(
            [str(self.exe), mode, self.base, "unused", str(target)],
            capture_output=True, text=True, timeout=60, cwd=self.temp.name)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return _parse_kv(run.stdout), target.read_bytes()

    def test_pure_barrier_quiesces_peers_before_reset(self):
        kv, _ = self.run_mode("barrier", b"")
        self.assertEqual(kv["resets"], "1")
        self.assertEqual(kv["violations"], "0")  # in_flight==1 at truncate
        self.assertEqual(kv["old_writes_after_truncate"], "0")
        self.assertGreaterEqual(int(kv["aborts"]), 1)
        self.assertGreaterEqual(int(kv["new_writes"]), 2)
        self.assertEqual(kv["done_workers"], "2")

    def test_multiworker_reset_quiesces_peers_and_no_old_bytes_leak(self):
        kv, data = self.run_mode("multi", bytes(TOTAL))
        self.assertEqual(kv["resets"], "1", kv)  # exactly one gated reset
        self.assertEqual(kv["violations"], "0")  # truncate only when quiesced
        self.assertEqual(kv["old_writes_after_truncate"], "0")
        aborts = sum(int(kv[f"aborts_{i}"]) for i in range(3))
        self.assertGreaterEqual(aborts, 1)  # a streaming peer was aborted
        for i in range(3):
            self.assertEqual(kv[f"outcome_{i}"], "done", kv)
        # Exact equality with the NEW representation proves no old byte
        # survived the truncate at any offset.
        self.assertEqual(data, BODY_V2)
        self.assertNotEqual(data, BODY_V1)

    def test_preserve_path_keeps_checkpoint_offset(self):
        initial = BODY_V1[:5000] + bytes(20000)
        kv, data = self.run_mode("preserve", initial)
        self.assertEqual(kv["outcome_0"], "done")
        self.assertEqual(kv["resets"], "0")
        self.assertGreaterEqual(int(kv["checkpoints_0"]), 1)
        # Redirect checkpoint fired at the saved segment current (5000),
        # so the preserved slice resumed there -- no restart from zero.
        self.assertEqual(int(kv["ckpt0_0"]), 5000)
        self.assertEqual(int(kv["current_0"]), 25000)
        self.assertEqual(data, BODY_V1[:25000])

    def test_retryable_503_surfaces_retry_after_through_adapter(self):
        initial = BODY_V1[:5000] + bytes(20000)
        kv, data = self.run_mode("busy", initial)
        self.assertEqual(kv["outcome_0"], "retryable")
        self.assertEqual(kv["retry_after_0"], "7")
        self.assertEqual(float(kv["retry_after_seconds_0"]), 7.0)
        self.assertEqual(kv["resets"], "0")
        self.assertEqual(data, initial)  # nothing written on a 503

    def test_header_contract(self):
        text = (ROOT / "native" / "download_redirect.h").read_text(encoding="utf-8")
        for required in ("class ResetBarrier", "begin_reset",
                         "wait_until_quiesced", "finish_reset",
                         "generation_check", "FetchOutcome::reset_aborted",
                         "fetch_for_segment", "fetch_for_single_stream",
                         "map_fetch_result", "was_reset_aborted",
                         "reset_ex", "CallerOutcome::retryable",
                         "reset_claim_lost"):
            self.assertIn(required, text)
        # generation_check is consulted at the outer loop, at the top of
        # the read loop, and again after WinHttpReadData before the sink.
        self.assertGreaterEqual(text.count("!request.generation_check()"), 3)
        # Backward compatible: legacy callers keep working because the
        # check is optional; no store knowledge leaked into the header.
        self.assertNotIn("Store::", text.replace("Store::checkpoint", ""))
        self.assertNotIn("struct Row", text)


if __name__ == "__main__":
    unittest.main()
