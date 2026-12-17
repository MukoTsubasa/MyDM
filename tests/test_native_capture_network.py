"""Isolated tests for the pure capture network-policy helpers in capture_parity.h.

These helpers make decisions only: no sockets are opened, no DNS is performed
and no WinHTTP pinning is claimed. Fixture DNS answers are supplied directly.
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CPP = r"""
#include "capture_parity.h"
#include <cassert>
#include <iostream>
#include <string>
using namespace capture_parity;

int main() {
    // --- DNS result policy: private / loopback / link-local / reserved /
    //     multicast / unspecified answers are all blocked.
    for (const char* address : {"127.0.0.1", "10.0.0.5", "172.16.0.9",
                                "172.31.255.1", "192.168.1.1", "169.254.169.254",
                                "100.64.0.1", "198.18.0.1", "0.0.0.0",
                                "224.0.0.1", "240.0.0.1", "255.255.255.255",
                                "::1", "::", "fc00::1", "fd00::1", "fe80::1",
                                "ff02::1", "2001:db8::1", "::ffff:127.0.0.1"})
        assert(validate_public_target("https://example.org/file", {address}) ==
               NetworkReject::non_public_dns);
    // Mixed public+private answers reject the whole set.
    assert(validate_public_target("https://example.org/file",
                                  {"8.8.8.8", "192.168.0.1"}) ==
           NetworkReject::mixed_dns);
    assert(validate_public_target("https://example.org/file",
                                  {"2606:4700:4700::1111", "127.0.0.1"}) ==
           NetworkReject::mixed_dns);
    // Empty and malformed answers.
    assert(validate_public_target("https://example.org/file", {}) ==
           NetworkReject::empty_dns);
    assert(validate_public_target("https://example.org/file", {"999.1.1.1"}) ==
           NetworkReject::invalid_dns_address);
    assert(validate_public_target("https://example.org/file", {"not-an-ip"}) ==
           NetworkReject::invalid_dns_address);
    assert(validate_public_target("https://example.org/file", {""}) ==
           NetworkReject::invalid_dns_address);
    // Clean public answers (including duplicates/case noise) pass.
    assert(is_public_target("https://example.org/file", {"8.8.8.8", "1.1.1.1"}));
    assert(is_public_target("https://example.org/file", {" 8.8.8.8 ", "8.8.8.8"}));
    assert(is_public_target("https://example.org/file",
                            {"2606:4700:4700::1111"}));

    // --- Host spellings: localhost names and alternate numeric IPs are
    //     blocked even when the supplied DNS answer is public.
    for (const char* url : {"http://localhost/file",
                            "http://LOCALHOST/file",
                            "http://foo.localhost/file",
                            "http://localhost.localdomain/file",
                            "http://printer.local/file",
                            "http://127.1/file",
                            "http://2130706433/file",
                            "http://0x7f000001/file",
                            "http://0177.0.0.1/file",
                            "http://0x7f.0.0.1/file",
                            "http://017700000001/file"})
        assert(!is_public_target(url, {"8.8.8.8"}));
    assert(validate_public_target("http://127.1/file", {"8.8.8.8"}) ==
           NetworkReject::alternate_numeric_host);
    assert(validate_public_target("http://0x7f000001/file", {"8.8.8.8"}) ==
           NetworkReject::alternate_numeric_host);
    assert(validate_public_target("http://localhost/file", {"8.8.8.8"}) ==
           NetworkReject::blocked_host);
    // Canonical private literal is non-public DNS, not a spelling problem.
    assert(validate_public_target("http://127.0.0.1/file", {"127.0.0.1"}) ==
           NetworkReject::non_public_dns);
    assert(validate_public_target("http://[::1]/file", {"::1"}) ==
           NetworkReject::non_public_dns);
    // An IP-literal host must be present in the validated answer set.
    assert(validate_public_target("http://8.8.8.8/file", {"1.1.1.1"}) ==
           NetworkReject::dns_address_mismatch);
    assert(is_public_target("http://8.8.8.8/file", {"8.8.8.8"}));

    // --- Redirect hops: scheme, userinfo, downgrade, destination DNS.
    const std::string cur = "https://example.org/start";
    assert(validate_redirect_target(cur, "https://example.org/next",
                                    {"8.8.8.8"}).allowed);
    assert(validate_redirect_target(cur, "https://cdn.example.org/next",
                                    {"8.8.8.8"}).allowed);
    // Upgrade http -> https on the same host is not a downgrade.
    assert(validate_redirect_target("http://example.org/start",
                                    "https://example.org/next",
                                    {"8.8.8.8"}).allowed);
    RedirectDecision d = validate_redirect_target(cur, "http://example.org/next",
                                                  {"8.8.8.8"});
    assert(!d.allowed && d.reason == NetworkReject::https_downgrade);
    d = validate_redirect_target(cur, "https://user:pass@example.org/next",
                                 {"8.8.8.8"});
    assert(!d.allowed && d.reason == NetworkReject::userinfo);
    d = validate_redirect_target(cur, "https://user@example.org/next",
                                 {"8.8.8.8"});
    assert(!d.allowed && d.reason == NetworkReject::userinfo);
    d = validate_redirect_target(cur, "ftp://example.org/next", {"8.8.8.8"});
    assert(!d.allowed && d.reason == NetworkReject::non_http_scheme);
    d = validate_redirect_target(cur, "file:///etc/passwd", {"8.8.8.8"});
    assert(!d.allowed && d.reason == NetworkReject::non_http_scheme);
    // Redirect to a private destination, by hostname-DNS and by literal.
    d = validate_redirect_target(cur, "https://internal.example.org/next",
                                 {"10.0.0.1"});
    assert(!d.allowed && d.reason == NetworkReject::non_public_dns);
    d = validate_redirect_target(cur, "https://169.254.169.254/latest/meta-data",
                                 {"169.254.169.254"});
    assert(!d.allowed && d.reason == NetworkReject::non_public_dns);
    d = validate_redirect_target(cur, "https://example.org/next",
                                 {"8.8.8.8", "192.168.1.1"});
    assert(!d.allowed && d.reason == NetworkReject::mixed_dns);
    // Relative targets are not validated directly; the caller absolutizes.
    d = validate_redirect_target(cur, "/next", {"8.8.8.8"});
    assert(!d.allowed && d.reason == NetworkReject::invalid_url);

    // --- Hop budget, single-hop and whole-chain forms.
    d = validate_redirect_target(cur, "https://example.org/next", {"8.8.8.8"},
                                 kMaxRedirectHops);
    assert(!d.allowed && d.reason == NetworkReject::too_many_redirects);
    d = validate_redirect_target(cur, "https://example.org/next", {"8.8.8.8"},
                                 kMaxRedirectHops - 1);
    assert(d.allowed);
    std::vector<RedirectHop> two = {
        {"https://example.org/a", {"8.8.8.8"}},
        {"https://cdn.example.org/b", {"1.1.1.1"}},
    };
    assert(validate_redirect_chain(cur, {"8.8.8.8"}, two, 2).allowed);
    std::vector<RedirectHop> three = two;
    three.push_back({"https://example.org/c", {"8.8.8.8"}});
    d = validate_redirect_chain(cur, {"8.8.8.8"}, three, 2);
    assert(!d.allowed && d.reason == NetworkReject::too_many_redirects);
    // Downgrade midway through a chain, and a bad initial target.
    std::vector<RedirectHop> downgrade = {
        {"https://example.org/a", {"8.8.8.8"}},
        {"http://example.org/b", {"8.8.8.8"}},
    };
    d = validate_redirect_chain(cur, {"8.8.8.8"}, downgrade);
    assert(!d.allowed && d.reason == NetworkReject::https_downgrade);
    d = validate_redirect_chain("https://example.org/", {"127.0.0.1"}, two);
    assert(!d.allowed && d.reason == NetworkReject::non_public_dns);

    // --- Resolved-endpoint binding: scheme/host/port + validated addresses.
    ResolvedEndpoint ep;
    NetworkReject reason = NetworkReject::invalid_url;
    assert(make_resolved_endpoint("https://example.org/file",
                                  {"8.8.8.8", "1.1.1.1"}, ep, &reason));
    assert(reason == NetworkReject::none && ep.valid() && ep.https &&
           ep.port == 443);
    const std::string binding = endpoint_binding(ep);
    assert(binding == "https://example.org:443|1.1.1.1,8.8.8.8");
    // Order and duplicates in the answer do not change the binding.
    assert(endpoint_matches(ep, "https://example.org/file",
                            {"1.1.1.1", "8.8.8.8", "8.8.8.8"}));
    assert(endpoint_binding("https://example.org:443/file",
                            {"8.8.8.8", "1.1.1.1"}) == binding);
    // Any change to scheme, port, host or address set breaks the match.
    assert(!endpoint_matches(ep, "http://example.org/file",
                             {"8.8.8.8", "1.1.1.1"}));
    assert(!endpoint_matches(ep, "https://example.org:8443/file",
                             {"8.8.8.8", "1.1.1.1"}));
    assert(!endpoint_matches(ep, "https://other.example.org/file",
                             {"8.8.8.8", "1.1.1.1"}));
    assert(!endpoint_matches(ep, "https://example.org/file", {"8.8.8.8"}));
    assert(!endpoint_matches(ep, "https://example.org/file",
                             {"8.8.8.8", "127.0.0.1"}));
    assert(endpoint_authority(ep) == "example.org:443");
    assert(endpoint_server_name(ep) == "example.org");
    // Failed construction yields no binding and an invalid endpoint.
    ResolvedEndpoint bad;
    assert(!make_resolved_endpoint("https://example.org/file",
                                   {"10.0.0.1"}, bad, &reason));
    assert(reason == NetworkReject::non_public_dns && !bad.valid() &&
           endpoint_binding(bad).empty());
    // IPv6 literal: brackets in the authority, bare host as server name.
    ResolvedEndpoint ep6;
    assert(make_resolved_endpoint("https://[2606:4700:4700::1111]/file",
                                  {"2606:4700:4700::1111"}, ep6));
    assert(endpoint_binding(ep6) ==
           "https://[2606:4700:4700::1111]:443|2606:4700:4700::1111");
    assert(endpoint_authority(ep6) == "[2606:4700:4700::1111]:443");
    assert(endpoint_server_name(ep6) == "2606:4700:4700::1111");

    // --- Header / cookie / referer inheritance across a redirect.
    const std::string from = "https://example.org/page?x=1#frag";
    const std::string same = "https://example.org/other";
    const std::string cross = "https://cdn.example.org/other";
    const std::string down = "http://example.org/other";
    assert(same_origin("https://example.org/a", "https://example.org:443/b"));
    assert(same_origin("https://EXAMPLE.org/a", same));
    assert(!same_origin(from, cross));
    assert(!same_origin(from, down));
    assert(!same_origin(from, "https://example.org:8443/other"));

    assert(may_inherit_capture_header(from, same, "User-Agent"));
    assert(may_inherit_capture_header(from, same, "accept-language"));
    assert(!may_inherit_capture_header(from, cross, "User-Agent"));
    assert(!may_inherit_capture_header(from, down, "User-Agent"));
    // Credentials and hop-by-hop/framing headers never transfer, even
    // same-origin and even from a hand-built map.
    for (const char* name : {"Authorization", "authorization", "Cookie",
                             "Proxy-Authorization", "Host", "Range",
                             "X-Custom-Header"})
        assert(!may_inherit_capture_header(from, same, name));

    std::map<std::string, std::string> captured = {
        {"User-Agent", "fixture-agent"},
        {"Authorization", "Bearer secret"},
        {"Cookie", "session=secret"},
        {"Accept", "video/*"},
        {"X-Injected", "bad\r\nX-Evil: yes"},
    };
    auto kept = headers_for_redirect(captured, from, same);
    assert(kept.size() == 2 && kept.at("user-agent") == "fixture-agent" &&
           kept.at("accept") == "video/*");
    assert(headers_for_redirect(captured, from, cross).empty());
    assert(headers_for_redirect(captured, from, down).empty());

    // Only the dedicated cookies field may supply a Cookie header, and only
    // to the same origin; injection-shaped values are refused.
    assert(may_forward_dedicated_cookies(from, same, "session=abc"));
    assert(!may_forward_dedicated_cookies(from, cross, "session=abc"));
    assert(!may_forward_dedicated_cookies(from, down, "session=abc"));
    assert(!may_forward_dedicated_cookies(from, same, ""));
    assert(!may_forward_dedicated_cookies(from, same, "a=b\r\nX-Evil: yes"));

    // Referer follows the same-origin rule and never carries a fragment.
    assert(redirect_referer(from, same) == "https://example.org/page?x=1");
    assert(may_forward_referer(from, same));
    assert(redirect_referer(from, cross).empty());
    assert(redirect_referer(from, down).empty());

    RedirectHeaderPolicy same_policy =
        redirect_header_policy(from, same, "session=abc");
    assert(same_policy.same_origin && same_policy.inherit_safe_headers &&
           same_policy.forward_dedicated_cookies && same_policy.forward_referer);
    RedirectHeaderPolicy cross_policy =
        redirect_header_policy(from, cross, "session=abc");
    assert(!cross_policy.same_origin && !cross_policy.inherit_safe_headers &&
           !cross_policy.forward_dedicated_cookies &&
           !cross_policy.forward_referer);
    // Without dedicated cookies the same-origin hop forwards none.
    assert(!redirect_header_policy(from, same).forward_dedicated_cookies);
    std::cout << "ok\n";
}
"""


class NativeCaptureNetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-capture-network-", dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "capture_network_fixture.cpp"
        source.write_text(CPP, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "capture_network_fixture.exe"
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

    def test_cpp_network_policy_assertions(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_header_does_not_claim_socket_pinning(self):
        # The helpers are decision logic only; guard against wording that
        # would let a reader believe the header itself pins a connection.
        text = (ROOT / "native" / "capture_parity.h").read_text(encoding="utf-8")
        self.assertIn("does not open sockets", text)
        self.assertIn("would void the", text)


if __name__ == "__main__":
    unittest.main()
