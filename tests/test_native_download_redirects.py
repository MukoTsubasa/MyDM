"""Native ranged-download redirect parity (native/http_parity.h).

Policy-only C++ harness compiled with zig, mirroring
tests/test_native_http_parity.py / test_native_capture_hops.py. The header
under test performs no I/O: main.cpp must still disable WinHTTP automatic
redirects in transfer_segment / the single-stream resume path, absolutize
Location with capture_parity::resolve_redirect_target, reprobe via
probe_segment_source, and apply the decisions (see the integration notes
in native/http_parity.h).
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "native/http_parity.h"
#include "native/capture_parity.h"
#include <cassert>
#include <cstdint>
#include <iostream>
#include <string>
#include <string_view>
using namespace http_parity;
using namespace std::literals;

namespace {

DownloadRedirectInput<char> segment_input() {
    DownloadRedirectInput<char> in;
    in.range.start = 5;
    in.range.end = 99;
    in.range.known_total = 100;
    in.range.ranged = true;
    in.range.sent_if_range = true;
    in.range.has_saved_bytes = true;
    in.status = 302;
    in.current_url = "https://example.org/file.bin";
    in.target_url = "https://example.org/file.bin?ticket=2";
    in.method = "GET";
    in.saved_validator = select_validator("\"v1\""sv, ""sv);
    return in;
}

Validator<char> reprobe_with(const char* etag, std::uint64_t total,
                             DownloadRedirectInput<char>& in) {
    in.has_reprobe = true;
    in.reprobed_total = total;
    in.reprobed_validator = select_validator(std::string_view(etag), ""sv);
    return in.reprobed_validator;
}

bool rejects_with(const DownloadRedirectDecision& d,
                  DownloadRedirectReason reason) {
    return d.action == DownloadRedirectAction::reject && d.reason == reason &&
           !d.reprobe_required && !d.preserve_partial &&
           !d.keep_range_if_range && std::string(d.next_method).empty();
}

} // namespace

int main() {
    assert(kMaxDownloadRedirectHops == capture_parity::kMaxRedirectHops);
    assert(kMaxDownloadRedirectHops == 10);
    // A 403 (e.g. an expired signed CDN link) is already refreshable; only a
    // peer making progress downgrades 403/410 to SERVER_BUSY. No mapping change
    // was needed for the cross-origin KVS case.
    assert(classify_http(403) == HttpDisposition::needs_refresh);
    assert(error_code(classify_http(403)) == std::string_view("NEEDS_REFRESH"));
    assert(classify_http(403, true) == HttpDisposition::server_busy);
    assert(classify_http(410) == HttpDisposition::needs_refresh);
    assert(classify_http(401) == HttpDisposition::auth_required);
    assert(classify_http(404) == HttpDisposition::fatal);
    assert(download_redirect_action_name(
               DownloadRedirectAction::follow_reprobe) ==
           std::string_view("follow_reprobe"));
    assert(download_redirect_reason_name(
               DownloadRedirectReason::https_downgrade) ==
           std::string_view("https_downgrade"));

    // Absolutization is the caller's job (capture_parity), feeding this
    // policy an absolute target string only.
    auto resolved = capture_parity::resolve_redirect_target(
        "https://example.org/a/file.bin", "next/../cdn/file.bin?x=1#frag");
    assert(resolved.ok && resolved.url == "https://example.org/a/cdn/file.bin?x=1");

    // --- Phase 1: same-origin hop must be re-probed before any byte.
    {
        auto in = segment_input();
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe);
        assert(d.reason == DownloadRedirectReason::none);
        assert(d.reprobe_required && !d.preserve_partial &&
               !d.resume_from_checkpoint && !d.restart_from_zero);
        assert(d.same_origin && d.keep_captured_headers &&
               d.keep_headers_same_origin && d.forward_dedicated_cookies &&
               !d.drop_captured_headers && !d.drop_cookies);
        assert(!d.keep_range_if_range); // not until revalidation matches
        assert(std::string(d.next_method) == "GET");
        assert(d.hops_followed == 1);
    }
    {
        // Explicit default port + case differences are still same-origin.
        auto in = segment_input();
        in.current_url = "https://EXAMPLE.org:443/file.bin";
        in.target_url = "https://example.org/other";
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe &&
               d.same_origin && d.keep_captured_headers);
    }

    // --- Phase 2: reprobe match preserves the checkpoint.
    {
        auto in = segment_input();
        reprobe_with("\"v1\"", 100, in);
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe);
        assert(!d.reprobe_required && d.preserve_partial &&
               d.resume_from_checkpoint && !d.restart_from_zero);
        assert(d.keep_range_if_range); // only now, after revalidation
        assert(d.keep_captured_headers && d.forward_dedicated_cookies);
        assert(std::string(d.next_method) == "GET");
    }
    {
        // Validator mismatch: never mix new-origin bytes into old offsets.
        auto in = segment_input();
        reprobe_with("\"v2\"", 100, in);
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::restart_zero);
        assert(d.reason == DownloadRedirectReason::validator_mismatch);
        assert(d.restart_from_zero && !d.preserve_partial &&
               !d.keep_range_if_range && !d.reprobe_required);
        assert(d.keep_captured_headers); // same-origin: headers still kept
    }
    {
        // Same validator, different total: also restart from zero.
        auto in = segment_input();
        reprobe_with("\"v1\"", 101, in);
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::restart_zero &&
               d.reason == DownloadRedirectReason::total_mismatch);
    }
    {
        // Matching validator but the ORIGINAL total was never known
        // (known_total == 0): with partial bytes on disk, an unknown size
        // is no evidence that they belong to the new representation, so
        // the checkpoint is discarded -- never preserved -- even though
        // the reprobe reports a total and the validator matches.
        auto in = segment_input();
        in.range.known_total = 0; // zero = unknown original total
        reprobe_with("\"v1\"", 100, in);
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::restart_zero &&
               d.reason == DownloadRedirectReason::total_mismatch);
        assert(d.restart_from_zero && !d.preserve_partial &&
               !d.resume_from_checkpoint && !d.keep_range_if_range &&
               !d.reprobe_required);
    }
    {
        // Saved bytes without any saved validator cannot be preserved.
        auto in = segment_input();
        in.saved_validator = Validator<char>{};
        reprobe_with("\"v1\"", 100, in);
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::restart_zero &&
               d.reason == DownloadRedirectReason::validator_mismatch);
    }
    {
        // Nothing saved yet: a successful reprobe proceeds with fresh
        // bounds; there is no checkpoint to preserve or discard.
        auto in = segment_input();
        in.range.start = 0;
        in.range.has_saved_bytes = false;
        in.saved_validator = Validator<char>{};
        reprobe_with("\"v9\"", 55, in);
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe &&
               !d.preserve_partial && !d.restart_from_zero &&
               !d.keep_range_if_range);
    }

    // --- Cross-origin: captured headers/cookies dropped from phase 1 on.
    {
        auto in = segment_input();
        in.target_url = "https://cdn.example.org/file.bin";
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe &&
               d.reprobe_required);
        assert(!d.same_origin && !d.keep_captured_headers &&
               !d.keep_headers_same_origin && !d.forward_dedicated_cookies);
        assert(d.drop_captured_headers && d.drop_cookies);
        assert(!d.keep_range_if_range);
    }
    {
        // Cross-origin preserve is content-based (validator+total match),
        // but captured state is still dropped.
        auto in = segment_input();
        in.target_url = "https://cdn.example.org/file.bin";
        reprobe_with("\"v1\"", 100, in);
        auto d = assess_download_redirect(in);
        assert(d.preserve_partial && d.resume_from_checkpoint &&
               d.keep_range_if_range);
        assert(!d.keep_captured_headers && d.drop_cookies);
    }
    {
        // http -> https upgrade is allowed but is a new origin.
        auto in = segment_input();
        in.current_url = "http://example.org/file.bin";
        in.target_url = "https://example.org/file.bin";
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe &&
               !d.same_origin && !d.keep_captured_headers);
    }
    {
        // A non-default port is a different origin.
        auto in = segment_input();
        in.target_url = "https://example.org:8443/file.bin";
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe &&
               !d.same_origin);
    }

    // --- Rejections.
    {
        auto in = segment_input();
        in.current_url = "https://example.org/file.bin";
        in.target_url = "http://example.org/file.bin";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::https_downgrade));
    }
    {
        auto in = segment_input();
        in.hops_followed = kMaxDownloadRedirectHops;
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::too_many_redirects));
        in.hops_followed = kMaxDownloadRedirectHops - 1;
        auto d = assess_download_redirect(in);
        assert(d.action == DownloadRedirectAction::follow_reprobe &&
               d.hops_followed == kMaxDownloadRedirectHops);
        in.hops_followed = 0;
        in.max_hops = 0;
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::too_many_redirects));
    }
    for (int status : {200, 206, 303, 304, 404, 500}) {
        auto in = segment_input();
        in.status = status;
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::invalid_redirect_status));
    }
    for (int status : {301, 302, 307, 308}) {
        auto in = segment_input();
        in.status = status;
        assert(assess_download_redirect(in).action ==
               DownloadRedirectAction::follow_reprobe);
    }
    {
        auto in = segment_input();
        in.target_url = "";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::missing_location));
        in.target_url = "  ";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::missing_location));
        // Relative targets must be absolutized by the caller first.
        in.target_url = "/other/path.bin";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::invalid_url));
        in.target_url = "ftp://example.org/file.bin";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::invalid_url));
        in.target_url = "https://user@example.org/file.bin";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::invalid_url));
        in.target_url = "https://example.org:99999/file.bin";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::invalid_url));
        in.target_url = "https://example.org/file bin";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::invalid_url));
    }
    {
        auto in = segment_input();
        in.method = "POST";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::unsupported_method));
        in.method = "head";
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::unsupported_method));
        in.method = "get"; // downloads: GET stays GET, case-insensitive
        assert(assess_download_redirect(in).action ==
               DownloadRedirectAction::follow_reprobe);
        in.method = ""; // empty means GET
        assert(assess_download_redirect(in).action ==
               DownloadRedirectAction::follow_reprobe);
    }
    {
        // This policy is for ranged requests only (segment / resume).
        auto in = segment_input();
        in.range.ranged = false;
        assert(rejects_with(assess_download_redirect(in),
                            DownloadRedirectReason::non_ranged_request));
    }

    // --- Wide-char (WinHTTP-style) inputs work through the same template.
    {
        DownloadRedirectInput<wchar_t> in;
        in.range.start = 5;
        in.range.end = 99;
        in.range.known_total = 100;
        in.range.ranged = true;
        in.range.sent_if_range = true;
        in.range.has_saved_bytes = true;
        in.status = 307;
        in.current_url = L"https://example.org/file.bin";
        in.target_url = L"https://cdn.example.org/file.bin";
        in.method = L"GET";
        in.saved_validator =
            select_validator(L"\"v1\""sv, L""sv);
        in.has_reprobe = true;
        in.reprobed_total = 100;
        in.reprobed_validator =
            select_validator(L"\"v1\""sv, L""sv);
        auto d = assess_download_redirect(in);
        assert(d.preserve_partial && d.keep_range_if_range &&
               !d.keep_captured_headers && d.drop_cookies);
        assert(std::string(download_redirect_reason_name(d.reason)) == "none");
    }

    std::cout << "ok\n";
}
"""


class NativeDownloadRedirectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-download-redirect-",
            dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "download_redirect_fixture.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "download_redirect_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360,
                cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_cpp_redirect_decision_matrix(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_403_is_needs_refresh_once_per_attempt(self):
        text = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        self.assertIn("row.error_code == L\"NEEDS_REFRESH\"", text)
        self.assertIn("refresh_expired_link(app, row, db, stop, &refreshed_url)",
                      text)
        self.assertIn("run_download_once(app, id, stop, refreshed_url,",
                      text)

    def test_header_is_policy_only_with_integration_notes(self):
        text = (ROOT / "native" / "http_parity.h").read_text(encoding="utf-8")
        for banned in ("#include <windows", "#include <winhttp",
                       "#include <winsock"):
            self.assertNotIn(banned, text.lower())
        for required in ("assess_download_redirect",
                         "DownloadRedirectDecision",
                         "kMaxDownloadRedirectHops",
                         "resolve_redirect_target",
                         "probe_segment_source", "may_preserve_partial",
                         "transfer_segment", "WINHTTP_DISABLE_REDIRECTS"):
            self.assertIn(required, text)


if __name__ == "__main__":
    unittest.main()
