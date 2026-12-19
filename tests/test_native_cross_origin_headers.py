"""Pure policy tests for cross-origin download-hop header replay (no network).

The helper lives in native/capture_parity.h and is compiled into a tiny C++
fixture with zig, like tests/test_native_capture_parity.py. It mirrors the
browser's strict-origin-when-cross-origin Referer rule and never lets
credentials or session-bearing fields leave their origin.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "native/capture_parity.h"
#include <cassert>
#include <iostream>
#include <string>
#include <vector>
using namespace capture_parity;

namespace {
using Headers = std::vector<std::pair<std::string, std::string>>;

bool has(const Headers& h, const std::string& name) {
    for (const auto& [key, value] : h)
        if (lower(key) == name) return true;
    return false;
}
std::string value(const Headers& h, const std::string& name) {
    for (const auto& [key, value] : h)
        if (lower(key) == name) return value;
    return "";
}
Headers captured() {
    return {
        {"User-Agent", "Mozilla/5.0 (Windows NT 10.0) Chrome/120"},
        {"Accept", "video/mp4,*/*"},
        {"Accept-Language", "en-US,en;q=0.9"},
        {"Accept-Encoding", "gzip, deflate"},
        {"Origin", "https://www.site.test"},
        {"Sec-Fetch-Mode", "navigate"},
        {"Sec-Fetch-Site", "same-origin"},
        {"Sec-Fetch-Dest", "video"},
        {"Upgrade-Insecure-Requests", "1"},
        {"Referer", "https://www.site.test/watch/4687?token=secret"},
        {"Cookie", "session=secret"},
        {"Authorization", "Bearer secret"},
        {"Proxy-Authorization", "Basic secret"},
        {"X-Auth-Token", "secret"},
        {"X-Session-Id", "secret"},
        {"X-CSRF-Token", "secret"},
        {"Range", "bytes=5000000-"},
        {"If-Range", "\"v1\""},
        {"Host", "www.site.test"},
        {"Content-Length", "10"},
        {"X-Custom", "drop-me"}
    };
}
} // namespace

int main() {
    const std::string page = "https://www.site.test/watch/4687?token=secret";
    Headers out = filter_headers_for_cross_origin_hop(captured(), page);

    // Browser-neutral fields a signed CDN needs survive the hop.
    assert(value(out, "user-agent") == "Mozilla/5.0 (Windows NT 10.0) Chrome/120");
    assert(value(out, "accept") == "video/mp4,*/*");
    assert(value(out, "accept-language") == "en-US,en;q=0.9");
    assert(value(out, "origin") == "https://www.site.test");
    assert(value(out, "sec-fetch-mode") == "navigate");
    assert(value(out, "sec-fetch-site") == "same-origin");
    assert(value(out, "sec-fetch-dest") == "video");
    assert(value(out, "upgrade-insecure-requests") == "1");

    // Referer is reduced to the origin ONLY -- no path, no query/token.
    assert(value(out, "referer") == "https://www.site.test/");
    assert(out.size() == 9); // 8 kept fields + the single reduced Referer

    // Credentials, session state and framing/range fields never cross.
    for (const char* dropped : {"cookie", "authorization", "proxy-authorization",
                               "x-auth-token", "x-session-id", "x-csrf-token",
                               "range", "if-range", "host", "content-length",
                               "accept-encoding", "x-custom"})
        assert(!has(out, dropped));

    // No captured Referer => no Referer invented from the page URL.
    Headers no_ref = captured();
    for (auto it = no_ref.begin(); it != no_ref.end(); ++it)
        if (lower(it->first) == "referer") { no_ref.erase(it); break; }
    Headers out2 = filter_headers_for_cross_origin_hop(no_ref, page);
    assert(!has(out2, "referer"));
    assert(value(out2, "user-agent") == "Mozilla/5.0 (Windows NT 10.0) Chrome/120");

    // Idempotent: a second cross-origin hop does not change the reduced set.
    assert(filter_headers_for_cross_origin_hop(out, page) == out);

    // Invalid origin input never produces a Referer, but still keeps UA.
    Headers out3 = filter_headers_for_cross_origin_hop(captured(), "not a url");
    assert(!has(out3, "referer"));
    assert(value(out3, "user-agent") == "Mozilla/5.0 (Windows NT 10.0) Chrome/120");

    // The wide (WinHTTP-shaped) overload behaves identically.
    std::vector<std::pair<std::wstring, std::wstring>> wide = {
        {L"User-Agent", L"Firefox/120"},
        {L"Referer", L"https://www.site.test/page?x=1"},
        {L"Cookie", L"session=secret"},
        {L"Sec-Fetch-Mode", L"no-cors"}
    };
    auto wide_out = filter_headers_for_cross_origin_hop(wide, L"https://www.site.test/page?x=1");
    auto wide_lower = [](std::wstring s) {
        for (wchar_t& c : s)
            if (c >= L'A' && c <= L'Z') c = wchar_t(c - L'A' + L'a');
        return s;
    };
    auto wide_has = [&](const std::wstring& n) {
        for (const auto& [key, value] : wide_out)
            if (wide_lower(key) == n) return true;
        return false;
    };
    auto wide_value = [&](const std::wstring& n) -> std::wstring {
        for (const auto& [key, value] : wide_out)
            if (wide_lower(key) == n) return value;
        return L"";
    };
    assert(wide_value(L"user-agent") == L"Firefox/120");
    assert(wide_value(L"referer") == L"https://www.site.test/");
    assert(wide_value(L"sec-fetch-mode") == L"no-cors");
    assert(!wide_has(L"cookie"));

    std::cout << "ok\n";
}
"""


class NativeCrossOriginHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-cross-origin-headers-",
            dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "cross_origin_fixture.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "cross_origin_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360, cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_cross_origin_header_policy(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_all_three_download_branches_use_the_filter(self):
        text = (ROOT / "native" / "download_redirect.h").read_text(encoding="utf-8")
        self.assertNotIn("headers.clear()", text)
        self.assertEqual(text.count("filter_headers_for_cross_origin_hop("), 3)
        # Same-origin hops keep their existing behaviour (no filter applied).
        self.assertIn(
            "if (!capture_parity::same_origin(current_narrow, target_narrow))", text)


if __name__ == "__main__":
    unittest.main()
