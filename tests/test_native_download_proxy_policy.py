"""Pure per-URL download proxy gate; never queries or changes proxy settings."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]

CPP = r"""
#include "download_proxy_policy.h"
#include <cassert>
#include <iostream>
#include <string>
using namespace download_proxy_policy;

int main() {
    const std::string url = "https://example.org:443/file?part=1";
    EffectiveDecision decision;
    assert(classify(url, decision) == Verdict::unknown);
    assert(!permits_direct_only(url, decision));

    decision.url = url;
    decision.route = Route::direct;
    decision.app_proxy_url = ""; // empty application setting proves nothing
    assert(classify(url, decision) == Verdict::unknown);
    decision.effective_per_url = true;
    assert(classify(url, decision) == Verdict::unknown);
    decision.direct_confirmed = true;
    assert(classify(url, decision) == Verdict::direct);
    assert(permits_direct_only(url, decision));

    // Effective decisions belong to ONE complete URL, never to a host or
    // earlier redirect hop. Scheme, port, path and query changes all refuse.
    for (const auto& different : {
             "https://example.org:443/file?part=2",
             "https://example.org:443/other?part=1",
             "https://example.org:444/file?part=1",
             "http://example.org:443/file?part=1",
             "https://other.example.org:443/file?part=1",
             "https://example.org:443/file?part=1#fragment",
             "ftp://example.org:443/file?part=1",
             "https://user@example.org:443/file?part=1",
             "https://example.org:443/file?part=1\n"}) {
        assert(classify(different, decision) == Verdict::unknown);
        assert(!permits_direct_only(different, decision));
    }
    decision.url = "ftp://example.org/file";
    assert(!permits_direct_only(decision.url, decision));
    decision.url = url;

    // App settings can coexist with a system proxy; a per-URL decision
    // overrides neither merely by being empty nor by being populated.
    decision.app_proxy_url = "http://app-proxy:8080";
    assert(classify(url, decision) == Verdict::direct); // confirmed bypass
    decision.bypass_list = "<local>;*.example.org";
    assert(classify(url, decision) == Verdict::direct); // confirmed, not guessed
    decision.direct_confirmed = false;
    assert(classify(url, decision) == Verdict::unknown);
    decision.direct_confirmed = true;
    decision.proxy_list = "proxy.example:8080";
    assert(classify(url, decision) == Verdict::unknown); // conflicting evidence
    decision.proxy_list.clear();
    decision.bypass_list.clear();

    decision.route = Route::named_proxy;
    decision.proxy_list = "proxy.example:8080";
    assert(classify(url, decision) == Verdict::proxied);
    assert(!permits_direct_only(url, decision));
    // Stale direct confirmation must not override an explicit proxy.
    decision.proxy_list.clear();
    assert(classify(url, decision) == Verdict::proxied);

    for (Route route : {Route::mixed_fallback, Route::pac_error,
                        Route::unknown, Route::unsupported_bypass}) {
        decision.route = route;
        decision.proxy_list = "proxy.example:8080; DIRECT";
        assert(classify(url, decision) == Verdict::unknown);
        assert(!permits_direct_only(url, decision));
        decision.proxy_list.clear();
        assert(!permits_direct_only(url, decision));
    }
    decision.route = Route::direct;
    decision.effective_per_url = false; // PAC lookup failed / not attempted
    assert(!permits_direct_only(url, decision));

    // Fresh authoritative decisions for redirected URLs may be assessed
    // independently. The prior direct verdict is not inherited.
    EffectiveDecision redirect;
    redirect.url = "http://cdn.example.org/item";
    redirect.effective_per_url = true;
    redirect.route = Route::named_proxy;
    assert(classify(redirect.url, redirect) == Verdict::proxied);
    redirect.route = Route::direct;
    assert(!permits_direct_only(redirect.url, redirect));
    redirect.direct_confirmed = true;
    assert(permits_direct_only(redirect.url, redirect));

    // Proxy endpoint parsing: only one unambiguous plain HTTP proxy.
    ProxyEndpoint endpoint;
    assert(parse_proxy_endpoint("proxy.example:8080", endpoint));
    assert(endpoint.host == "proxy.example" && endpoint.port == 8080);
    assert(parse_proxy_endpoint("http://proxy.example:8080/", endpoint));
    assert(!parse_proxy_endpoint("https://proxy.example:8080", endpoint));
    assert(!parse_proxy_endpoint("proxy.example", endpoint));
    assert(!parse_proxy_endpoint("user:pass@proxy.example:8080", endpoint));
    assert(!parse_proxy_endpoint("proxy.example:0", endpoint));
    assert(parse_proxy_list("http=p1:8080;https=p2:8443", false, endpoint));
    assert(endpoint.port == 8080);
    assert(parse_proxy_list("http=p1:8080;https=p2:8443", true, endpoint));
    assert(endpoint.port == 8443);
    assert(parse_proxy_list("p1:8080; p1:8080", false, endpoint));
    assert(!parse_proxy_list("p1:8080; DIRECT", false, endpoint));
    assert(!parse_proxy_list("p1:8080; p2:8080", false, endpoint));
    assert(!parse_proxy_list("ftp=p1:21", false, endpoint));
    assert(!parse_proxy_list("http=p1:8080;http=p2:8080", false, endpoint));
    // A scheme-specific list that does not cover this scheme is not direct.
    assert(!parse_proxy_list("http=p1:8080", true, endpoint));

    EffectiveDecision planned;
    planned.url = url;
    planned.effective_per_url = true;
    planned.route = Route::named_proxy;
    planned.proxy_endpoint = ProxyEndpoint{"proxy.example", 8080};
    assert(plan(url, planned).kind == RoutePlan::Kind::named_proxy);
    planned.proxy_endpoint = {};
    assert(plan(url, planned).kind == RoutePlan::Kind::unsupported);
    planned.route = Route::direct;
    planned.direct_confirmed = true;
    assert(plan(url, planned).kind == RoutePlan::Kind::direct);

    // Bypass evaluation is tri-state over a deliberately small subset.
    assert(bypass_state("example.org", "localhost;127.0.0.1") ==
           BypassState::no_match);
    assert(bypass_state("example.org", "*.example.org") == BypassState::match);
    assert(bypass_state("sub.example.org", "*.example.org") ==
           BypassState::match);
    assert(bypass_state("localhost", "<local>") == BypassState::match);
    assert(bypass_state("printer", "<local>") == BypassState::match);
    assert(bypass_state("example.org", "<local>") == BypassState::no_match);
    assert(bypass_state("example.org", "foo*bar") == BypassState::unknown);
    assert(bypass_state("example.org", "proxy:8080") == BypassState::unknown);
    assert(url_host("https://Example.ORG:8443/a") == "example.org");
    assert(url_host("http://[::1]:8080/") == "::1");
    std::cout << "ok\n";
}
"""


class NativeDownloadProxyPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-download-proxy-policy-",
            dir=isolated if isolated.is_dir() else None,
        )
        source = pathlib.Path(cls.temp.name) / "download_proxy_policy_fixture.cpp"
        source.write_text(CPP, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "download_proxy_policy_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++17", "-O0", "-I", str(ROOT / "native"),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360, cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_cpp_policy(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
