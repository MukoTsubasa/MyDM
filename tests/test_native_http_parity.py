"""Isolated native transfer-policy tests; never use installed Beta/user state."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]

# Compile an independent consumer: this header is intentionally not included
# in main.cpp yet. The harness checks both narrow and WinHTTP-style wide input.
HARNESS = r"""
#include "native/http_parity.h"
#include <cassert>
#include <chrono>
#include <cstdint>
#include <limits>
#include <string_view>
using namespace http_parity;
using namespace std::literals;

int main() {
    assert(classify_http(200) == HttpDisposition::success);
    assert(classify_http(206) == HttpDisposition::success);
    for (int status : {408, 425, 429, 500, 503, 599})
        assert(classify_http(status) == HttpDisposition::retryable);
    for (int status : {401, 407})
        assert(classify_http(status) == HttpDisposition::auth_required);
    for (int status : {403, 410}) {
        assert(classify_http(status) == HttpDisposition::needs_refresh);
        assert(classify_http(status, true) == HttpDisposition::server_busy);
    }
    assert(classify_http(416) == HttpDisposition::range_416);
    for (int status : {0, 201, 302, 404, 499, 600})
        assert(classify_http(status) == HttpDisposition::fatal);
    assert(error_code(classify_http(416)) == "RANGE_416");
    assert(error_code(classify_http(403)) == "NEEDS_REFRESH");
    assert(error_code(classify_http(401)) == "AUTH_REQUIRED");
    assert(error_code(classify_http(503)) == "HTTP_RETRYABLE");
    // Peer progress excludes this worker's own writes and never goes stale.
    assert(!peer_advanced(10, 10, 0));  // nobody wrote
    assert(!peer_advanced(10, 15, 5));  // only this worker wrote
    assert(peer_advanced(10, 15, 4));   // another worker wrote too
    assert(peer_advanced(10, 20, 0));   // peers only
    assert(!peer_advanced(15, 10, 0));  // non-monotonic input never lies
    // Refreshable link errors outrank every other terminal failure.
    assert(failure_priority("NEEDS_REFRESH"sv) >
           failure_priority("HTTP_FATAL"sv));
    assert(failure_priority("AUTH_REQUIRED"sv) >
           failure_priority("DISK"sv));
    assert(failure_priority("HTTP_RETRYABLE"sv) > failure_priority(""sv));
    assert(failure_priority(L"AUTH_REQUIRED"sv) ==
           failure_priority("AUTH_REQUIRED"sv));

    auto range = parse_content_range(L" bytes\t5-9/10 "sv);
    assert(range && range->first == 5 && range->last == 9 && range->total == 10);
    range = parse_content_range("bytes 0-0/1");
    assert(range && range->total == 1);
    for (auto bad : {"", "bytes */10", "bytes 0-0/*", "bytes 0-0/0",
                     "bytes 1-0/10", "bytes 0-10/10", "bytes 0-1",
                     "Bytes 0-1/10", "bytes 0-1/10junk", "bytes 0-1/10\n",
                     "bytes +0-1/10", "bytes 0--1/10",
                     "bytes 18446744073709551616-2/10",
                     "bytes 0-1/9223372036854775808"})
        assert(!parse_content_range(bad));
    assert(parse_content_length("0"sv) == 0);
    assert(!parse_content_length("12x"sv));
    assert(!parse_content_length("-1"sv));
    assert(!parse_content_length("9223372036854775808"sv));

    auto etag = select_validator(L"\"version-1\""sv, L""sv);
    auto same = select_validator(L"\"version-1\""sv, L""sv);
    auto changed = select_validator(L"\"version-2\""sv, L""sv);
    auto weak = select_validator(L"W/\"version-1\""sv, L""sv);
    assert(etag.kind == ValidatorKind::strong_etag);
    assert(!weak && !select_validator("\"bad\rvalue\""sv, ""sv));
    assert(matching_validator(etag, same));
    assert(!matching_validator(etag, changed));
    assert(!matching_validator(etag, select_validator(L""sv,
        L"Sun, 06 Nov 1994 08:49:37 GMT"sv)));
    assert(parse_http_date("Sun, 06 Nov 1994 08:49:37 GMT"sv));
    assert(!parse_http_date("Mon, 06 Nov 1994 08:49:37 GMT"sv));
    assert(!parse_http_date("Sun, 31 Feb 1994 08:49:37 GMT"sv));
    assert(!parse_http_date("Sun, 06 Nov 1994 08:49:37 PST"sv));
    auto lm = select_validator(L"W/\"weak\""sv,
                               L"Sun, 06 Nov 1994 08:49:37 GMT"sv);
    assert(lm.kind == ValidatorKind::last_modified);
    // Identity order: a usable Last-Modified wins over an ETag (mirrors and
    // edges disagree on tags); the ETag is still recorded when there is no
    // date, and a weak tag never is.
    auto both = select_validator(L"\"version-1\""sv,
                                 L"Sun, 06 Nov 1994 08:49:37 GMT"sv);
    assert(both.kind == ValidatorKind::last_modified);
    assert(both.value == L"Sun, 06 Nov 1994 08:49:37 GMT");
    assert(select_validator(L"\"version-1\""sv, L""sv).kind ==
           ValidatorKind::strong_etag);
    assert(saved_validator(L"W/\"weak\""sv).kind == ValidatorKind::none);
    assert(!may_preserve_partial(100, 100, weak, weak));
    assert(may_preserve_partial(100, 100, etag, same));
    assert(!may_preserve_partial(100, 101, etag, same));
    assert(!may_preserve_partial(100, 0, etag, same));
    assert(!may_preserve_partial(0, 100, etag, changed));
    assert(!may_preserve_partial(0, 100, lm, lm));
    assert(!may_preserve_partial(0, 0, etag, same));
    assert(may_preserve_partial(100, 100, lm, lm));
    // The refresh path may keep an ETag-described partial at the same size:
    // the byte-sampling resume check that follows is the real identity test.
    assert(!may_preserve_partial(100, 100, etag, lm));
    assert(may_preserve_partial(100, 100, etag, lm, false, true));
    assert(!may_preserve_partial(100, 101, etag, lm, false, true));

    // Resume identity: size mismatch is hard; validator mismatch at the same
    // size is soft and must be resolved by sampling, not by failing.
    using http_parity::SourceIdentity;
    auto identity = [](std::uint64_t saved_total, std::uint64_t fresh_total,
                       std::string_view saved, std::string_view fresh,
                       bool ignore_lm = false) {
        return http_parity::compare_saved_source(
            saved_total, fresh_total, saved, fresh, ignore_lm);
    };
    assert(identity(100, 100, "\"a\"", "\"a\"") == SourceIdentity::same);
    assert(identity(100, 101, "\"a\"", "\"a\"") == SourceIdentity::hard_changed);
    assert(identity(0, 101, "\"a\"", "\"a\"") == SourceIdentity::same);
    assert(identity(100, 100, "\"a\"", "\"b\"") == SourceIdentity::soft_mismatch);
    assert(identity(100, 100, "\"a\"",
                    "Sun, 06 Nov 1994 08:49:37 GMT") ==
           SourceIdentity::soft_mismatch);
    assert(identity(100, 100, "size:100", "\"a\"") ==
           SourceIdentity::soft_mismatch);
    assert(identity(100, 100, "", "\"a\"") == SourceIdentity::soft_mismatch);
    assert(identity(100, 100, "", "") == SourceIdentity::same);
    assert(identity(100, 100, "Sun, 06 Nov 1994 08:49:37 GMT",
                    "Mon, 07 Nov 1994 08:49:37 GMT", true) ==
           SourceIdentity::same);
    assert(identity(100, 100, "Sun, 06 Nov 1994 08:49:37 GMT",
                    "Mon, 07 Nov 1994 08:49:37 GMT", false) ==
           SourceIdentity::soft_mismatch);

    RangeRequest request{5, 9, 10, true, true, true};
    auto assess = [&](int status, std::wstring_view cr, std::wstring_view cl,
                      Validator<wchar_t> validator) {
        return assess_response(status, request, cr, cl, etag, validator);
    };
    assert(assess(206, L"bytes 5-9/10", L"5", same) == RangeDecision::accept);
    request.known_total = 0;
    assert(assess(206, L"bytes 5-9/10", L"5", same) == RangeDecision::restart_confirm);
    request.known_total = 10;
    assert(assess(206, L"bytes 4-9/10", L"6", same) ==
           RangeDecision::protocol_error);
    assert(assess(206, L"bytes 5-9/11", L"5", same) ==
           RangeDecision::restart_confirm);
    assert(assess(206, L"bytes 5-9/10", L"4", same) ==
           RangeDecision::protocol_error);
    assert(assess(206, L"bytes 5-9/10", L"oops", same) ==
           RangeDecision::protocol_error);
    assert(assess(206, L"bytes 5-9/10x", L"5", same) ==
           RangeDecision::protocol_error);
    assert(assess(206, L"bytes 5-9/10", L"", changed) ==
           RangeDecision::restart_confirm);
    assert(assess(206, L"bytes 5-9/10", L"", {}) ==
           RangeDecision::restart_confirm);
    assert(assess(206, L"bytes 5-9/10", L"", changed) ==
           RangeDecision::restart_confirm);
    assert(assess(200, L"", L"10", same) ==
           RangeDecision::retry_without_if_range);
    request.sent_if_range = false;
    assert(assess(200, L"", L"10", same) == RangeDecision::restart_confirm);
    assert(assess(206, L"bytes 5-9/10", L"5", same) == RangeDecision::accept);
    assert(assess(416, L"", L"", same) == RangeDecision::range_416);
    request.sent_if_range = true;
    request.start = 0;
    request.end = 0;
    assert(assess(206, L"bytes 0-0/10", L"1", {}) ==
           RangeDecision::restart_confirm);
    request.has_saved_bytes = false;
    assert(assess(206, L"bytes 0-0/10", L"1", {}) ==
           RangeDecision::restart_confirm); // saved probe validator still exists
    request.start = 5;
    request.end = 4;
    assert(assess(206, L"bytes 5-9/10", L"5", same) ==
           RangeDecision::protocol_error);
    request.start = 0;
    request.end = 0;
    assert(assess_response(206, request, L"bytes 0-0/10"sv, L"1"sv,
                           Validator<wchar_t>{}, Validator<wchar_t>{}) ==
           RangeDecision::accept);
    request.ranged = false;
    assert(assess(200, L"", L"10", {}) == RangeDecision::accept);
    assert(assess(200, L"", L"9", {}) == RangeDecision::protocol_error);
    assert(assess(200, L"", L"invalid", {}) == RangeDecision::protocol_error);
    request.has_saved_bytes = true;
    assert(assess(200, L"", L"10", {}) == RangeDecision::restart_zero);
    request.has_saved_bytes = false;
    assert(assess(206, L"bytes 0-0/10", L"1", same) ==
           RangeDecision::protocol_error);

    assert(at_eof(true, 5, 10, 10, 9) == ReadDecision::complete);
    assert(at_eof(true, 5, 8, 10, 9) == ReadDecision::retry_from_offset);
    assert(at_eof(true, 5, 5, 10, 9) == ReadDecision::retry_from_offset);
    assert(at_eof(true, 5, 11, 10, 9) == ReadDecision::protocol_error);
    assert(at_eof(false, 0, 0, 0) == ReadDecision::complete);
    assert(at_eof(false, 0, 3, 0) == ReadDecision::complete);
    assert(at_eof(false, 0, 8, 10) == ReadDecision::restart_zero);
    assert(at_eof(false, 0, 10, 10) == ReadDecision::complete);
    assert(at_eof(false, 0, 11, 10) == ReadDecision::protocol_error);
    assert(next_attempt(2, true) == 0);
    assert(next_attempt(5, false) == max_attempts);
    assert(worker_backoff(0, 1.0) == 0.5);
    assert(worker_backoff(1, 0.5) == 0.5);
    assert(worker_backoff(999999, 1.0) == 30.0);
    assert(worker_backoff(3, -1.0) == 0);
    assert(queue_backoff(1) == 30.0);
    assert(queue_backoff(2) == 60.0);
    assert(queue_backoff(4) == 240.0);
    assert(queue_backoff(100000) == 240.0);

    auto now = *parse_http_date("Sun, 06 Nov 1994 08:49:37 GMT"sv);
    assert(retry_delay(0, 0, "3.25"sv, now) == 3.25);
    assert(retry_delay(0, 0, "120"sv, now) == 60);
    assert(retry_delay(0, 0, "Sun, 06 Nov 1994 08:50:07 GMT"sv, now) == 30);
    assert(retry_delay(0, 0, "Sun, 06 Nov 1994 08:48:37 GMT"sv, now) == 0);
    for (auto bad : {"-20", "NaN", "10x", "5.", "1\r\n2", "1e9"}) {
        assert(retry_delay(1, 1, std::string_view(bad), now) == 1);
    }
    assert(retry_delay(999, 1, "0"sv, now) == 30);

    // ---- Synthetic size validator (captured jobs with no ETag/date) ------
    assert(synthetic_size_validator<wchar_t>(std::uint64_t(4687)) == L"size:4687");
    assert(is_synthetic_size_validator(L"size:4687"sv));
    assert(!is_synthetic_size_validator(L"\"size:4687\""sv));
    assert(!is_synthetic_size_validator(L"size:"sv));
    assert(synthetic_size_total(L"size:4687"sv) == 4687);
    assert(synthetic_size_total(L"size:12x"sv) == 0);
    auto synthetic = saved_validator(L"size:4687"sv);
    assert(synthetic.kind == ValidatorKind::synthetic_size && bool(synthetic));
    // A real ETag/date always takes precedence and stays If-Range-able.
    assert(saved_validator(L"\"v1\""sv).kind == ValidatorKind::strong_etag);
    assert(send_if_range(saved_validator(L"\"v1\""sv), false));
    assert(!send_if_range(synthetic, false));           // never If-Range
    assert(!send_if_range(saved_validator(L"size:1"sv), false));
    // Resume is accepted when the total matches, refused when it changed.
    RangeRequest synth_req{0, 9, 10, true, false, true};
    auto synth_saved = saved_validator(L"size:10"sv);
    assert(assess_response(206, synth_req, L"bytes 0-9/10"sv, L"10"sv,
                           synth_saved, {}) == RangeDecision::accept);
    assert(assess_response(206, synth_req, L"bytes 0-9/11"sv, L"10"sv,
                           synth_saved, {}) == RangeDecision::restart_confirm);
    // A different saved total with the same served total restarts.
    auto synth_old = saved_validator(L"size:9"sv);
    RangeRequest synth_saved_req{5, 9, 10, true, false, true};
    assert(assess_response(206, synth_saved_req, L"bytes 5-9/10"sv, L"5"sv,
                           synth_old, {}) == RangeDecision::restart_confirm);
    // preserved only when both sides are the same synthetic total.
    assert(may_preserve_partial(10, 10, synth_saved, synth_saved));
    assert(!may_preserve_partial(10, 10, synth_saved, synth_old));
    assert(!may_preserve_partial(10, 10, synth_saved, etag));

    // ---- Connect / Send-GET loop decisions -----------------------------
    assert(kConnectAttempts == 4);
    // A 403 with no hint to drop goes to the refresh flow.
    assert(classify_connect_attempt(403, false, false, false, false, false) ==
           ConnectRetry::refresh);
    assert(classify_connect_attempt(401, false, false, false, false, false) ==
           ConnectRetry::refresh);
    // A 403 from a signed hint is retried once through the durable URL.
    assert(classify_connect_attempt(403, false, true, false, false, false) ==
           ConnectRetry::retry_origin);
    // Transient failures retry the origin.
    assert(classify_connect_attempt(0, true, false, false, false, false) ==
           ConnectRetry::retry_origin);
    for (int status : {408, 429, 500, 503, 599})
        assert(classify_connect_attempt(status, false, false, false, false, false) ==
               ConnectRetry::retry_origin);
    // A range-ignoring 200 where 206 was proven retries.
    assert(classify_connect_attempt(200, false, false, true, true, false) ==
           ConnectRetry::retry_origin);
    assert(classify_connect_attempt(200, false, false, false, true, false) ==
           ConnectRetry::fail);
    // Terminal: pinning rejection, disk error, plain 404.
    assert(classify_connect_attempt(403, false, false, false, false, true) ==
           ConnectRetry::fail);
    assert(classify_connect_attempt(0, false, false, false, false, false, true) ==
           ConnectRetry::fail);
    assert(classify_connect_attempt(404, false, false, false, false, false) ==
           ConnectRetry::fail);
    // Backoff: 1s, 2s, 4s, then capped; Retry-After wins up to its cap.
    assert(connect_backoff_ms(0) == 1000);
    assert(connect_backoff_ms(1) == 2000);
    assert(connect_backoff_ms(2) == 4000);
    assert(connect_backoff_ms(9) == 4000);
    assert(connect_backoff_ms(0, 10) == 10000);
    assert(connect_backoff_ms(0, 999) == kConnectRetryAfterCapSeconds * 1000);
}
"""


class NativeHttpParityTests(unittest.TestCase):
    def test_compiled_policy_harness(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig is required to compile the portable C++ header")
        preferred_temp = pathlib.Path(tempfile.gettempdir()) / "opencode"
        with tempfile.TemporaryDirectory(
            prefix="mydm-http-parity-",
            dir=preferred_temp if preferred_temp.is_dir() else None,
        ) as folder:
            source = pathlib.Path(folder) / "http_parity_test.cpp"
            executable = pathlib.Path(folder) / "http_parity_test.exe"
            source.write_text(HARNESS, encoding="utf-8")
            compile_result = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT),
                 str(source), "-o", str(executable)],
                capture_output=True, text=True, timeout=420,
            )
            self.assertEqual(compile_result.returncode, 0,
                             compile_result.stdout + compile_result.stderr)
            run_result = subprocess.run(
                [str(executable)], capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(run_result.returncode, 0,
                             run_result.stdout + run_result.stderr)

    def test_probe_replays_filtered_headers_and_synthesises_for_captures(self):
        text = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        begin = text.index("bool pinned_transfer_probe(")
        probe = text[begin:text.index("bool probe_segment_source(", begin)]
        # Cross-origin hops reuse the download path's filter (which removes
        # Cookie/Authorization and reduces Referer) instead of dropping all.
        self.assertIn("filter_headers_for_cross_origin_hop", probe)
        self.assertIn("capture_parity::same_origin", probe)
        self.assertIn("captured_referer", probe)
        # The synthetic validator is only for captures, after a clean 206.
        self.assertIn("synthetic_size_validator", probe)
        self.assertIn('row.origin == L"captured"', probe)
        # The probe's own Range is always set, never taken from the capture.
        self.assertIn('req.headers = {{L"Range", L"bytes=" + std::to_wstring(probe_start)',
                      probe)
        self.assertIn('probe_start + probe_length - 1', probe)


if __name__ == "__main__":
    unittest.main()
