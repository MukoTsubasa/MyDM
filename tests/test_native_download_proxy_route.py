"""Windows DEFAULT_PROXY route adapter: isolated configuration, no settings changed."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

CPP = r"""
#include "download_proxy_route.h"
#include <cassert>
#include <iostream>
using namespace download_proxy_route;
using namespace download_proxy_policy;
int main() {
    const std::string url = "https://example.org/a?b=1";
    Snapshot clean;
    clean.session = {true, WINHTTP_ACCESS_TYPE_NO_PROXY, L"", L""};
    clean.machine = clean.session;
    clean.user_queried = true;
    int case_number = 0;
    auto verify = [&](const Snapshot& s, Verdict verdict,
                       std::wstring_view app = {}, std::wstring_view bypass = {}) {
        const auto d = decide(url, s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                              app, bypass);
        ++case_number;
        if (classify(url, d) != verdict)
            std::cerr << "case " << case_number << ": actual "
                      << static_cast<int>(classify(url, d)) << " expected "
                      << static_cast<int>(verdict) << "\n";
        assert(classify(url, d) == verdict);
        assert(permits_direct_only(url, d) == (verdict == Verdict::direct));
        assert(classify("https://example.org/a?b=2", d) == Verdict::unknown);
    };
    verify(clean, Verdict::direct);
    // IE/WPAD is configured but unused by DEFAULT_PROXY. Even failure to
    // query IE cannot invalidate a static, consistent WinHTTP direct route.
    clean.auto_detect = true;
    clean.auto_config_url = L"http://pac.example/wpad.dat";
    clean.user_proxy = L"ie-proxy:8080";
    clean.user_bypass = L"*.example.org";
    verify(clean, Verdict::direct);
    clean.user_queried = false;
    verify(clean, Verdict::direct);
    clean.user_queried = true;
    clean = Snapshot{};
    clean.session = {true, WINHTTP_ACCESS_TYPE_NO_PROXY, L"", L""};
    clean.machine = clean.session;
    clean.user_queried = true;
    assert(classify(url, decide(url, clean, WINHTTP_ACCESS_TYPE_NO_PROXY)) ==
            Verdict::unknown);
    clean.session.queried = false;
    verify(clean, Verdict::unknown);
    clean.session.queried = true;
    clean.machine.queried = false;
    verify(clean, Verdict::unknown);
    clean.machine.queried = true;
    // Automatic/PAC actually effective is never inferred direct, even if
    // the machine registry is direct and a request query has no proxy name.
    clean.session.access_type = WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY;
    clean.auto_detect = true;
    verify(clean, Verdict::unknown);
    clean.auto_detect = false;
    clean.auto_config_url = L"http://pac.example/proxy.pac";
    verify(clean, Verdict::unknown);
    clean.auto_config_url.clear();
    clean.session.access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    verify(clean, Verdict::unknown);
    clean.session.access_type = WINHTTP_ACCESS_TYPE_NO_PROXY;
    clean.session.proxy = L"proxy:8080"; // inconsistent NO_PROXY result
    verify(clean, Verdict::unknown);
    clean.session.proxy.clear();
    clean.machine.proxy = L"stale:8080";
    verify(clean, Verdict::unknown);
    clean.machine.proxy.clear();
    clean.session.access_type = WINHTTP_ACCESS_TYPE_NAMED_PROXY;
    clean.session.proxy = L"proxy:8080";
    verify(clean, Verdict::unknown); // unexplained session override
    verify(clean, Verdict::proxied, L"proxy:8080"); // explicit app proxy
    clean.session.proxy = L"proxy:8080; DIRECT";
    // Even if classified as named, a proxy list with fallback never passes.
    assert(!permits_direct_only(url, decide(url, clean,
        WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, L"proxy:8080; DIRECT")));
    clean.session.proxy = L"proxy:8080";
    clean.session.bypass = L"<local>";
    verify(clean, Verdict::unknown);
    // <local> cannot match example.org, so the proxy route remains usable.
    verify(clean, Verdict::proxied, L"proxy:8080", L"<local>");
    clean.session.bypass.clear();
    clean.session = {true, WINHTTP_ACCESS_TYPE_NO_PROXY, L"", L""};
    clean.machine = {true, WINHTTP_ACCESS_TYPE_NAMED_PROXY, L"system:8080", L""};
    verify(clean, Verdict::unknown); // never trust explicit NO_PROXY override
    clean.session = clean.machine;
    verify(clean, Verdict::proxied); // system default proxy, no bypass
    clean.session.proxy = L"different:8080";
    verify(clean, Verdict::unknown); // registry changed after session open
    clean.session = clean.machine;
    clean.machine.bypass = L"localhost";
    clean.session.bypass = L"localhost";
    verify(clean, Verdict::proxied); // bypass definitely does not match this host
    clean.session = {true, WINHTTP_ACCESS_TYPE_NO_PROXY, L"", L""};
    clean.machine = {true, WINHTTP_ACCESS_TYPE_NO_PROXY, L"", L""};
    clean.user_proxy = L"user:8080";
    clean.user_bypass = L"*.example.org";
    verify(clean, Verdict::direct); // IE only, not inherited
    clean.user_proxy.clear();
    clean.user_bypass.clear();
    verify(clean, Verdict::unknown, L"app:8080");
    verify(clean, Verdict::unknown, {}, L"*.example.org");
    clean.auto_detect = true;
    verify(clean, Verdict::direct); // WPAD configured, not used
    clean.auto_detect = false;
    clean.auto_config_url = L"http://pac.example/proxy.pac";
    verify(clean, Verdict::direct); // PAC configured in IE, not used
    clean.session.access_type = WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY;
    verify(clean, Verdict::unknown); // PAC effective on an automatic session
    clean.session.access_type = WINHTTP_ACCESS_TYPE_NO_PROXY;
    clean.auto_config_url.clear();
    auto initial = decide(url, clean, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
    assert(permits_direct_only(url, initial));
    assert(!permits_direct_only("https://example.org/redirect", initial));
    clean.machine = {true, WINHTTP_ACCESS_TYPE_NAMED_PROXY, L"new:8080", L""};
    verify(clean, Verdict::unknown); // changed since WinHttpOpen: fail closed
    assert(!permits_direct_only("https://example.org/redirect",
        decide("https://example.org/redirect", clean,
               WINHTTP_ACCESS_TYPE_DEFAULT_PROXY)));
    clean.machine = {true, WINHTTP_ACCESS_TYPE_NO_PROXY, L"", L""};
    verify(clean, Verdict::direct);
    assert(permits_direct_only("https://example.org/redirect",
        decide("https://example.org/redirect", clean,
               WINHTTP_ACCESS_TYPE_DEFAULT_PROXY))); // fresh hop, fresh check

    // The named-proxy route exposes a usable endpoint only when the
    // effective static list has exactly one applicable HTTP proxy.
    {
        Snapshot s;
        s.session = {true, WINHTTP_ACCESS_TYPE_NAMED_PROXY, L"system:8080", L""};
        s.machine = s.session;
        s.user_queried = true;
        auto d = decide(url, s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
        assert(classify(url, d) == Verdict::proxied);
        assert(d.proxy_endpoint.valid());
        assert(d.proxy_endpoint.host == "system" && d.proxy_endpoint.port == 8080);
        assert(plan(url, d).kind == RoutePlan::Kind::named_proxy);
        s.session.proxy = L"http=p1:8080;https=p2:8443";
        s.machine = s.session;
        d = decide("https://example.org/x", s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
        assert(d.proxy_endpoint.port == 8443);
        d = decide("http://example.org/x", s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
        assert(d.proxy_endpoint.port == 8080);
        s.session.proxy = L"p1:8080; p2:8080"; // ambiguous: no endpoint
        s.machine = s.session;
        d = decide(url, s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
        assert(classify(url, d) == Verdict::proxied);
        assert(!d.proxy_endpoint.valid());
        assert(plan(url, d).kind == RoutePlan::Kind::unsupported);
        // A bypass list is never guessed into a direct verdict.
        s.session.proxy = L"system:8080";
        s.machine = s.session;
        s.session.bypass = L"*.example.org";
        s.machine.bypass = L"*.example.org";
        d = decide(url, s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
        assert(classify(url, d) == Verdict::unknown);
        s.session.bypass.clear();
        s.machine.bypass.clear();
        // Explicit app proxy (http URL form) with no bypass is usable.
        s.session.proxy = L"http://app:3128";
        s.machine = s.session;
        d = decide(url, s, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, L"http://app:3128");
        assert(classify(url, d) == Verdict::proxied);
        assert(d.proxy_endpoint.valid() && d.proxy_endpoint.port == 3128);
    }

    HINTERNET session = WinHttpOpen(L"route-test", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                                    WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    assert(session);
    auto live = inspect(session);
    auto selected = select(session, L"https://example.org/a?b=1",
                           WINHTTP_ACCESS_TYPE_DEFAULT_PROXY);
    assert(selected.url == url);
    if (live.session.queried && live.machine.queried &&
        live.session.access_type == WINHTTP_ACCESS_TYPE_NO_PROXY &&
        live.machine.access_type == WINHTTP_ACCESS_TYPE_NO_PROXY &&
        live.session.proxy.empty() && live.machine.proxy.empty() &&
        live.session.bypass.empty() && live.machine.bypass.empty())
        assert(classify(url, selected) == Verdict::direct);
    assert(classify(url, selected) != Verdict::proxied ||
           !permits_direct_only(url, selected));
    std::cout << "default session=" << live.session.access_type
              << " machine=" << live.machine.access_type
              << " user=" << live.user_queried
              << " wpad=" << live.auto_detect
               << " pac=" << !live.auto_config_url.empty()
               << " user_proxy=" << !live.user_proxy.empty()
               << " machine_proxy=" << !live.machine.proxy.empty()
               << " session_proxy=" << !live.session.proxy.empty()
               << " verdict=" << static_cast<int>(classify(url, selected)) << "\n";
    WinHttpCloseHandle(session);

    session = WinHttpOpen(L"route-test", WINHTTP_ACCESS_TYPE_NO_PROXY,
                          WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    assert(session);
    // Even a NO_PROXY session must refuse if ANY other setting is unknown.
    selected = select(session, L"https://example.org/a?b=1",
                      WINHTTP_ACCESS_TYPE_NO_PROXY, L"configured:8080");
    assert(!permits_direct_only(url, selected));
    WinHttpCloseHandle(session);
    // apply_proxy sets a session override; no global setting changes.
    session = WinHttpOpen(L"route-test", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                          WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    assert(session);
    WINHTTP_PROXY_INFO override_info{};
    override_info.dwAccessType = WINHTTP_ACCESS_TYPE_NAMED_PROXY;
    override_info.lpszProxy = const_cast<wchar_t*>(L"127.0.0.1:3128");
    override_info.lpszProxyBypass = const_cast<wchar_t*>(L"<local>");
    assert(WinHttpSetOption(session, WINHTTP_OPTION_PROXY,
                            &override_info, sizeof(override_info)));
    selected = select(session, L"https://example.org/a?b=1",
                       WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                       L"127.0.0.1:3128", L"<local>");
    assert(!permits_direct_only(url, selected));
    // No bypass still refuses a named app proxy; request-level inspection
    // can see configuration before send, not a proved per-URL socket route.
    override_info.lpszProxyBypass = const_cast<wchar_t*>(L"");
    assert(WinHttpSetOption(session, WINHTTP_OPTION_PROXY,
                            &override_info, sizeof(override_info)));
    selected = select(session, L"https://example.org/a?b=1",
                       WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, L"127.0.0.1:3128");
    assert(classify(url, selected) == Verdict::proxied);
    HINTERNET connection = WinHttpConnect(session, L"example.org", 443, 0);
    assert(connection);
    HINTERNET request = WinHttpOpenRequest(connection, L"GET", L"/a?b=1",
                                          nullptr, WINHTTP_NO_REFERER,
                                          WINHTTP_DEFAULT_ACCEPT_TYPES,
                                          WINHTTP_FLAG_SECURE);
    assert(request);
    WINHTTP_PROXY_INFO request_proxy{};
    DWORD request_size = sizeof(request_proxy);
    assert(WinHttpQueryOption(request, WINHTTP_OPTION_PROXY,
                              &request_proxy, &request_size));
    assert(request_proxy.dwAccessType == WINHTTP_ACCESS_TYPE_NAMED_PROXY);
    if (request_proxy.lpszProxy) GlobalFree(request_proxy.lpszProxy);
    if (request_proxy.lpszProxyBypass) GlobalFree(request_proxy.lpszProxyBypass);
    WinHttpCloseHandle(request);
    WinHttpCloseHandle(connection);
    WinHttpCloseHandle(session);
    std::cout << "ok\n";
}
"""


class NativeDownloadProxyRouteTests(unittest.TestCase):
    def test_windows_route(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        with tempfile.TemporaryDirectory(
            prefix="mydm-ap-proxy-route-",
            dir=isolated if isolated.is_dir() else None,
        ) as tmp:
            source = pathlib.Path(tmp) / "route.cpp"
            exe = pathlib.Path(tmp) / "route.exe"
            source.write_text(CPP, encoding="utf-8")
            build = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT / "native"),
                 str(source), "-lwinhttp", "-o", str(exe)],
                cwd=tmp, capture_output=True, text=True, timeout=360,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], cwd=tmp, capture_output=True,
                                 text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            self.assertIn("ok", run.stdout)
            self.assertIn("default session=", run.stdout)
            print(run.stdout.strip())


if __name__ == "__main__":
    unittest.main()
