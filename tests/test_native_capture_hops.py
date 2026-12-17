"""Isolated tests for redirect absolutization / hop-loop / proxy helpers.

These helpers make decisions only: no sockets are opened, no DNS is
performed and no WinHTTP pinning or redirect-following is claimed. Fixture
DNS answers are supplied directly to the C++ harness compiled against
native/capture_parity.h.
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

namespace {
std::string resolved_ok(const std::string& base, const std::string& location) {
    RedirectResolution r = resolve_redirect_target(base, location);
    assert(r.ok && r.reason == NetworkReject::none);
    return r.url;
}
NetworkReject resolved_reject(const std::string& base, const std::string& location) {
    RedirectResolution r = resolve_redirect_target(base, location);
    assert(!r.ok && r.url.empty());
    return r.reason;
}
} // namespace

int main() {
    // --- RFC 3986 dot-segment removal (path component only).
    assert(remove_dot_segments("/a/b/c/./../../g") == "/a/g");
    assert(remove_dot_segments("mid/content=5/../6") == "mid/6");
    assert(remove_dot_segments("/a/b/.") == "/a/b/");
    assert(remove_dot_segments("/a/b/..") == "/a/");
    assert(remove_dot_segments("/../x") == "/x");
    assert(remove_dot_segments("/a//b") == "/a//b"); // empty segments kept

    // --- Relative resolution against the current path.
    const std::string base = "https://example.org/a/b/c?old=1#frag";
    assert(resolved_ok(base, "d") == "https://example.org/a/b/d");
    assert(resolved_ok(base, "./d") == "https://example.org/a/b/d");
    assert(resolved_ok(base, "../d") == "https://example.org/a/d");
    assert(resolved_ok(base, "../../d") == "https://example.org/d");
    assert(resolved_ok(base, "../../../d") == "https://example.org/d");
    assert(resolved_ok(base, "d/e/../f?x=1#frag") ==
           "https://example.org/a/b/d/f?x=1");
    assert(resolved_ok(base, ".") == "https://example.org/a/b/");
    assert(resolved_ok(base, "..") == "https://example.org/a/");
    assert(resolved_ok(base, "d/") == "https://example.org/a/b/d/");
    // A path reference never inherits the base query.
    assert(resolved_ok("https://example.org/a/b?old=1", "c") ==
           "https://example.org/a/c");
    // Empty base path merges as "/" + reference; trailing-slash base kept.
    assert(resolved_ok("https://example.org", "d") == "https://example.org/d");
    assert(resolved_ok("https://example.org/a/b/", "d") ==
           "https://example.org/a/b/d");

    // --- Absolute-path, query-only and fragment-only references.
    assert(resolved_ok(base, "/x") == "https://example.org/x");
    assert(resolved_ok(base, "/x/./y/../z?q=2#f") == "https://example.org/x/z?q=2");
    assert(resolved_ok(base, "?y=2") == "https://example.org/a/b/c?y=2");
    assert(resolved_ok(base, "?y=2#frag") == "https://example.org/a/b/c?y=2");
    assert(resolved_ok("https://example.org", "?y=2") == "https://example.org/?y=2");
    assert(resolved_ok(base, "#section") == "https://example.org/a/b/c?old=1");
    // Explicit port and IPv6 authority survive inheritance.
    assert(resolved_ok("https://example.org:443/a/b", "/x") ==
           "https://example.org:443/x");
    assert(resolved_ok("https://[2606:4700:4700::1111]:8443/a/b", "/x") ==
           "https://[2606:4700:4700::1111]:8443/x");
    assert(resolved_ok("https://[2606:4700:4700::1111]:8443/a/b", "../x") ==
           "https://[2606:4700:4700::1111]:8443/x");

    // --- Scheme-relative and absolute references.
    assert(resolved_ok(base, "//cdn.example.org/x?y=1#f") ==
           "https://cdn.example.org/x?y=1");
    assert(resolved_ok("http://example.org/a", "//cdn.example.org/x") ==
           "http://cdn.example.org/x");
    assert(resolved_ok(base, "//cdn.example.org:8443/a/../b") ==
           "https://cdn.example.org:8443/b");
    assert(resolved_ok(base, "https://EXAMPLE.org/A/../B#frag") ==
           "https://EXAMPLE.org/B");
    assert(resolved_ok(base, "HTTP://example.org/x") == "HTTP://example.org/x");
    assert(resolved_ok(base, "https://example.org") == "https://example.org");

    // --- Rejections: scheme, userinfo, malformed and smuggled whitespace.
    assert(resolved_reject(base, "") == NetworkReject::missing_location);
    assert(resolved_reject(base, "ftp://example.org/x") ==
           NetworkReject::non_http_scheme);
    assert(resolved_reject(base, "javascript:alert(1)") ==
           NetworkReject::non_http_scheme);
    assert(resolved_reject(base, "data:text/plain,x") ==
           NetworkReject::non_http_scheme);
    assert(resolved_reject(base, "file:///etc/passwd") ==
           NetworkReject::non_http_scheme);
    assert(resolved_reject(base, "https:example.org/x") ==
           NetworkReject::invalid_url);
    assert(resolved_reject(base, "https:///x") == NetworkReject::invalid_url);
    assert(resolved_reject(base, "https://user@example.org/x") ==
           NetworkReject::userinfo);
    assert(resolved_reject(base, "https://user:pass@example.org/x") ==
           NetworkReject::userinfo);
    assert(resolved_reject(base, "//user@example.org/x") ==
           NetworkReject::userinfo);
    assert(resolved_reject(base, "///x") == NetworkReject::invalid_url);
    assert(resolved_reject(base, "//") == NetworkReject::invalid_url);
    assert(resolved_reject(base, " https://example.org/x") ==
           NetworkReject::invalid_url);
    assert(resolved_reject(base, "https://example.org/a b") ==
           NetworkReject::invalid_url);
    assert(resolved_reject(base, "/a\tb") == NetworkReject::invalid_url);
    assert(resolved_reject(base, "/a\r\nX-Evil: 1") == NetworkReject::invalid_url);
    assert(resolved_reject(base, "/\\evil.example/x") == NetworkReject::invalid_url);
    assert(resolved_reject(base, "\\\\evil.example/x") == NetworkReject::invalid_url);
    assert(resolved_reject(base, "https:\\\\example.org/x") ==
           NetworkReject::invalid_url);
    // A colon in the first segment is a scheme position, never a path.
    assert(resolved_reject(base, "a:b") == NetworkReject::non_http_scheme);
    assert(resolved_reject(base, "1abc://example.org/x") ==
           NetworkReject::invalid_url);
    // '@' or ':' later in a path/query are ordinary data.
    assert(resolved_ok(base, "/@user/a:b?x=a@b") ==
           "https://example.org/@user/a:b?x=a@b");
    // An invalid current URL cannot be a resolution base.
    assert(resolved_reject("ftp://example.org/a", "/x") ==
           NetworkReject::non_http_scheme);
    assert(resolved_reject("not a url", "/x") == NetworkReject::invalid_url);
    // String-out convenience form agrees.
    std::string out;
    NetworkReject reason = NetworkReject::none;
    assert(resolve_redirect_target(base, "../d", out, &reason) &&
           out == "https://example.org/a/d" && reason == NetworkReject::none);
    assert(!resolve_redirect_target(base, "ftp://example.org/", out, &reason) &&
           out.empty() && reason == NetworkReject::non_http_scheme);

    // --- Method table for 301/302/303/307/308.
    auto method = [](unsigned status, const char* m) {
        return redirect_method_decision(status, m);
    };
    assert(method(301, "GET").valid_status && method(301, "GET").next_method == "GET" &&
           !method(301, "GET").drop_body);
    assert(method(302, "HEAD").valid_status &&
           method(302, "HEAD").next_method == "HEAD" && !method(302, "HEAD").drop_body);
    assert(method(301, "POST").next_method == "GET" && method(301, "POST").drop_body);
    assert(method(302, "POST").next_method == "GET" && method(302, "POST").drop_body);
    assert(method(303, "POST").next_method == "GET" && method(303, "POST").drop_body);
    assert(method(303, "PUT").next_method == "GET" && method(303, "PUT").drop_body);
    assert(method(303, "HEAD").next_method == "HEAD" && !method(303, "HEAD").drop_body);
    assert(method(303, "GET").next_method == "GET" && !method(303, "GET").drop_body);
    assert(method(301, "PUT").next_method == "PUT" &&
           method(301, "PUT").preserve_body && !method(301, "PUT").drop_body);
    assert(method(302, "DELETE").next_method == "DELETE" &&
           method(302, "DELETE").preserve_body);
    assert(method(307, "POST").next_method == "POST" &&
           method(307, "POST").preserve_body && !method(307, "POST").drop_body);
    assert(method(308, "PATCH").next_method == "PATCH" &&
           method(308, "PATCH").preserve_body);
    assert(method(307, "GET").next_method == "GET" && !method(307, "GET").drop_body);
    // Method case is normalized; empty defaults to GET like Capture.
    assert(method(302, "post").next_method == "GET");
    assert(method(307, "post").next_method == "POST");
    assert(method(303, "").next_method == "GET");
    for (unsigned status : {200u, 300u, 304u, 404u})
        assert(!method(status, "GET").valid_status);
    assert(redirect_next_method(302, "POST") == "GET");
    assert(redirect_next_method(308, "POST") == "POST");
    assert(redirect_next_method(200, "GET").empty());

    // --- Hop loop: same-origin POST -> GET plan, header policy, advance.
    std::map<std::string, std::string> captured = {
        {"User-Agent", "fixture-agent"},
        {"Accept", "video/*"},
        {"Content-Type", "application/octet-stream"},
        {"Authorization", "Bearer secret"},
        {"Cookie", "session=secret"},
    };
    HopLoop loop;
    assert(make_direct_hop_loop("https://example.org/a/start?x=1#frag",
                                {"8.8.8.8"}, "POST", captured, "session=abc",
                                loop));
    assert(loop.valid && loop.method == "POST" && loop.hops_followed == 0);
    RedirectHopPlan plan = loop.plan_redirect(302, "next", {"8.8.8.8"});
    assert(plan.follow && plan.reason == NetworkReject::none);
    assert(plan.from_url == "https://example.org/a/start?x=1");
    assert(plan.target_url == "https://example.org/a/next");
    assert(plan.next_method == "GET" && plan.drop_body && !plan.preserve_body);
    assert(plan.hops_followed == 1);
    assert(plan.header_policy.same_origin && plan.header_policy.inherit_safe_headers &&
           plan.header_policy.forward_dedicated_cookies &&
           plan.header_policy.forward_referer);
    // Body dropped: content-type goes too; credentials never inherited.
    assert(plan.headers.size() == 2 && plan.headers.at("user-agent") == "fixture-agent" &&
           plan.headers.at("accept") == "video/*");
    assert(plan.referer == "https://example.org/a/start?x=1");
    assert(plan.forward_cookies == "session=abc");
    assert(plan.target_endpoint.valid() &&
           endpoint_server_name(plan.target_endpoint) == "example.org");
    assert(loop.advance(plan));
    assert(loop.current_url == "https://example.org/a/next" &&
           loop.method == "GET" && loop.hops_followed == 1 &&
           loop.dedicated_cookies == "session=abc" &&
           loop.headers.count("user-agent") == 1);

    // 307 preserves POST + body headers same-origin.
    HopLoop loop307;
    assert(make_direct_hop_loop("https://example.org/a/start", {"8.8.8.8"}, "POST",
                                captured, "session=abc", loop307));
    RedirectHopPlan plan307 = loop307.plan_redirect(307, "/a/again", {"1.1.1.1"});
    assert(plan307.follow && plan307.next_method == "POST" &&
           plan307.preserve_body && !plan307.drop_body);
    assert(plan307.headers.at("content-type") == "application/octet-stream");
    assert(!plan307.headers.count("authorization"));

    // --- Hop loop: cross-origin strips captured headers/cookies/referer.
    HopLoop cross;
    assert(make_direct_hop_loop("https://example.org/a/start", {"8.8.8.8"}, "GET",
                                captured, "session=abc", cross));
    RedirectHopPlan xplan = cross.plan_redirect(
        301, "https://cdn.example.org/file", {"8.8.8.8"});
    assert(xplan.follow && xplan.target_url == "https://cdn.example.org/file");
    assert(!xplan.header_policy.same_origin &&
           !xplan.header_policy.inherit_safe_headers &&
           !xplan.header_policy.forward_dedicated_cookies &&
           !xplan.header_policy.forward_referer);
    assert(xplan.headers.empty() && xplan.referer.empty() &&
           xplan.forward_cookies.empty());
    assert(xplan.target_endpoint.valid() &&
           endpoint_server_name(xplan.target_endpoint) == "cdn.example.org");
    assert(xplan.next_method == "GET" && !xplan.drop_body);
    assert(cross.advance(xplan) && cross.current_url == "https://cdn.example.org/file" &&
           cross.dedicated_cookies.empty() && cross.headers.empty());

    // --- Hop loop: downgrade, bad targets, carried state, exhaustion.
    HopLoop https_loop;
    assert(make_direct_hop_loop("https://example.org/start", {"8.8.8.8"}, "GET",
                                {}, "", https_loop));
    RedirectHopPlan bad = https_loop.plan_redirect(
        302, "http://example.org/next", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::https_downgrade);
    // Downgrade is also caught between hops after a successful advance.
    RedirectHopPlan hop1 = https_loop.plan_redirect(302, "/mid", {"8.8.8.8"});
    assert(hop1.follow && https_loop.advance(hop1));
    bad = https_loop.plan_redirect(302, "http://example.org/end", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::https_downgrade);
    hop1 = https_loop.plan_redirect(302, "/end", {"8.8.8.8"});
    assert(hop1.follow && https_loop.advance(hop1) && https_loop.hops_followed == 2);

    HopLoop stop_loop;
    assert(make_direct_hop_loop("https://example.org/start", {"8.8.8.8"}, "GET",
                                {}, "", stop_loop));
    bad = stop_loop.plan_redirect(302, "https://internal.example.org/x",
                                  {"10.0.0.1"});
    assert(!bad.follow && bad.reason == NetworkReject::non_public_dns);
    bad = stop_loop.plan_redirect(302, "https://user@example.org/x", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::userinfo);
    bad = stop_loop.plan_redirect(302, "ftp://example.org/x", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::non_http_scheme);
    bad = stop_loop.plan_redirect(302, "", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::missing_location);
    bad = stop_loop.plan_redirect(200, "/x", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::invalid_redirect_status);
    bad = stop_loop.plan_redirect(302, "/x", {});
    assert(!bad.follow && bad.reason == NetworkReject::empty_dns);
    assert(stop_loop.hops_followed == 0 && stop_loop.current_url ==
           "https://example.org/start"); // failed plans never advance state
    RedirectHopPlan forged = stop_loop.plan_redirect(302, "/x", {"8.8.8.8"});
    forged.hops_followed = 7;
    assert(!stop_loop.advance(forged));

    // Hop exhaustion at an explicit budget and at the shared default.
    HopLoop limited;
    assert(make_direct_hop_loop("https://example.org/0", {"8.8.8.8"}, "GET", {},
                                "", limited, 2));
    for (const char* next : {"/1", "/2"}) {
        RedirectHopPlan step = limited.plan_redirect(302, next, {"8.8.8.8"});
        assert(step.follow && limited.advance(step));
    }
    bad = limited.plan_redirect(302, "/3", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::too_many_redirects);
    HopLoop zero;
    assert(make_direct_hop_loop("https://example.org/0", {"8.8.8.8"}, "GET", {},
                                "", zero, 0));
    bad = zero.plan_redirect(302, "/1", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::too_many_redirects);

    // Initial target is validated like a hop target.
    HopLoop invalid;
    assert(!make_direct_hop_loop("https://example.org/", {"127.0.0.1"}, "GET",
                                 {}, "", invalid));
    assert(!invalid.valid && invalid.reason == NetworkReject::non_public_dns);
    assert(!make_direct_hop_loop("http://localhost/", {"8.8.8.8"}, "GET", {},
                                 "", invalid) &&
           invalid.reason == NetworkReject::blocked_host);
    bad = invalid.plan_redirect(302, "/x", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::blocked_host);

    // --- Proxy applicability: local DNS only when direct/bypassed.
    ProxyDnsDecision direct = proxy_dns_decision(false, false, true);
    assert(direct.applicability == ProxyDnsApplicability::local_dns_applies &&
           direct.local_dns_validation_applies && !direct.fail_closed_stop);
    ProxyDnsDecision bypassed = proxy_dns_decision(true, true, true);
    assert(bypassed.applicability == ProxyDnsApplicability::local_dns_applies &&
           bypassed.local_dns_validation_applies && !bypassed.fail_closed_stop);
    ProxyDnsDecision proxied = proxy_dns_decision(true, false, true);
    assert(proxied.applicability == ProxyDnsApplicability::proxy_resolves_remotely &&
           !proxied.local_dns_validation_applies && proxied.fail_closed_stop);
    // Not a capture probe: still inapplicable locally, but does not stop.
    ProxyDnsDecision proxied_other = proxy_dns_decision(true, false, true, false);
    assert(!proxied_other.local_dns_validation_applies &&
           !proxied_other.fail_closed_stop);
    ProxyDnsDecision unknown = proxy_dns_decision(false, false, false);
    assert(unknown.applicability == ProxyDnsApplicability::unknown_fail_closed &&
           !unknown.local_dns_validation_applies && unknown.fail_closed_stop);
    assert(std::string(proxy_dns_applicability_name(direct.applicability)) ==
           "local_dns_applies");
    assert(std::string(proxy_dns_applicability_name(proxied.applicability)) ==
           "proxy_resolves_remotely");
    assert(std::string(proxy_dns_applicability_name(unknown.applicability)) ==
           "unknown_fail_closed");
    assert(std::string(network_reject_name(
               NetworkReject::proxy_resolution_inapplicable)) ==
           "proxy_resolution_inapplicable");

    // A proxied (or undecided) capture-probe loop fails closed before any
    // hop is planned, even with a perfectly public DNS answer.
    HopLoop denied;
    assert(!make_hop_loop("https://example.org/", {"8.8.8.8"}, "GET", {}, "",
                          proxied, denied));
    assert(!denied.valid &&
           denied.reason == NetworkReject::proxy_resolution_inapplicable);
    bad = denied.plan_redirect(302, "/x", {"8.8.8.8"});
    assert(!bad.follow && bad.reason == NetworkReject::proxy_resolution_inapplicable);
    HopLoop undecided;
    assert(!make_hop_loop("https://example.org/", {"8.8.8.8"}, "GET", {}, "",
                          ProxyDnsDecision{}, undecided));
    assert(undecided.reason == NetworkReject::proxy_resolution_inapplicable);
    HopLoop allowed_bypass;
    assert(make_hop_loop("https://example.org/", {"8.8.8.8"}, "GET", {}, "",
                         bypassed, allowed_bypass) &&
           allowed_bypass.plan_redirect(302, "/x", {"8.8.8.8"}).follow);

    std::cout << "ok\n";
}
"""


class NativeCaptureHopsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-capture-hops-", dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "capture_hops_fixture.cpp"
        source.write_text(CPP, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "capture_hops_fixture.exe"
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

    def test_cpp_hop_planning_assertions(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_header_is_policy_only_no_pinning_claim(self):
        text = (ROOT / "native" / "capture_parity.h").read_text(encoding="utf-8")
        self.assertIn("Pure policy only", text)
        self.assertIn("do NOT pin a connection", text)
        self.assertIn("only meaningful when the connection goes direct", text)


if __name__ == "__main__":
    unittest.main()
