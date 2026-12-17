"""Isolated tests for the pure connect-plan (DNS-pinning) logic in
native/capture_parity.h (plan_connect / is_genuinely_pinned).

These helpers make decisions only: no sockets are opened, no DNS is
performed and no transport is pinned by the header itself. Fixture DNS
answers are supplied directly to the C++ harness compiled against
native/capture_parity.h. The transport decision record lives in
native/CAPTURE_PINNING_SPIKE.md.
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
    ProxyDnsDecision direct = proxy_dns_decision(false, false, true);
    assert(direct.local_dns_validation_applies && !direct.fail_closed_stop);
    ProxyDnsDecision proxied_probe = proxy_dns_decision(true, false, true);
    assert(proxied_probe.fail_closed_stop &&
           proxied_probe.applicability ==
               ProxyDnsApplicability::proxy_resolves_remotely);
    ProxyDnsDecision unknown_probe = proxy_dns_decision(false, false, false);
    ProxyDnsDecision proxied_other = proxy_dns_decision(true, false, true, false);
    assert(!proxied_other.fail_closed_stop &&
           !proxied_other.local_dns_validation_applies);

    // --- https by hostname: never pinned, custom transport required.
    //     WinHTTP would derive SNI/cert name from the connect hostname.
    ConnectPlan plan;
    NetworkReject reason = NetworkReject::invalid_url;
    assert(plan_connect("https://example.org/file", {"8.8.8.8", "1.1.1.1"},
                        direct, plan, &reason));
    assert(reason == NetworkReject::none && plan.ok && plan.valid());
    assert(plan.endpoint.valid() && plan.endpoint.https &&
           plan.endpoint.host == "example.org" && plan.endpoint.port == 443);
    // Deterministic address choice: first in sorted binding order,
    // regardless of the order the resolver supplied.
    assert(plan.connect_address == "1.1.1.1");
    assert(plan.binding == "https://example.org:443|1.1.1.1,8.8.8.8");
    assert(plan.authority == "example.org:443");
    assert(plan.server_name == "example.org");
    assert(!plan.use_proxy && !plan.host_is_ip_literal);
    assert(plan.sni_strategy == SniStrategy::custom_transport_required);
    assert(std::string(sni_strategy_name(plan.sni_strategy)) ==
           "custom_transport_required");
    assert(!plan.pinned && !is_genuinely_pinned(plan));
    ConnectPlan reversed;
    assert(plan_connect("https://example.org/file", {"1.1.1.1", "8.8.8.8"},
                        direct, reversed));
    assert(reversed.connect_address == plan.connect_address &&
           reversed.binding == plan.binding);
    // The 3-argument by-value convenience form agrees.
    ConnectPlan by_value = plan_connect("https://example.org/file",
                                        {"8.8.8.8", "1.1.1.1"}, direct);
    assert(by_value.ok && by_value.connect_address == "1.1.1.1" &&
           !by_value.pinned && !is_genuinely_pinned(by_value));

    // Forged pinned=true on an https hostname plan is still not genuine,
    // whichever strategy flag is also forged.
    ConnectPlan forged = plan;
    forged.pinned = true;
    assert(!is_genuinely_pinned(forged));
    forged.sni_strategy = SniStrategy::ip_connect_with_host_header;
    assert(!is_genuinely_pinned(forged));
    forged.sni_strategy = SniStrategy::hostname_connect;
    assert(!is_genuinely_pinned(forged));

    // --- http by hostname: dialing the validated IP needs no TLS name,
    //     so ip_connect_with_host_header is genuinely pinned.
    assert(plan_connect("http://example.org/file", {"8.8.8.8", "1.1.1.1"},
                        direct, plan, &reason));
    assert(plan.ok && plan.connect_address == "1.1.1.1" &&
           plan.authority == "example.org:80" &&
           plan.server_name == "example.org");
    assert(plan.sni_strategy == SniStrategy::ip_connect_with_host_header);
    assert(plan.pinned && is_genuinely_pinned(plan));
    // Tampering with the dialed address, authority or server name, or
    // claiming a proxy, breaks genuineness even when pinned stays true.
    ConnectPlan tampered = plan;
    tampered.connect_address = "9.9.9.9";
    assert(!is_genuinely_pinned(tampered));
    tampered = plan; tampered.authority = "evil.example.org:80";
    assert(!is_genuinely_pinned(tampered));
    tampered = plan; tampered.server_name = "evil.example.org";
    assert(!is_genuinely_pinned(tampered));
    tampered = plan; tampered.use_proxy = true;
    assert(!is_genuinely_pinned(tampered));
    tampered = plan; tampered.sni_strategy = SniStrategy::hostname_connect;
    assert(!is_genuinely_pinned(tampered));
    tampered = plan; tampered.endpoint.addresses = {"8.8.8.8"};
    assert(!is_genuinely_pinned(tampered)); // connect_address not in set

    // --- https IP-literal: pinned only when cert name == dialed IP.
    assert(plan_connect("https://8.8.8.8/file", {"8.8.8.8"}, direct, plan));
    assert(plan.ok && plan.host_is_ip_literal &&
           plan.connect_address == "8.8.8.8" &&
           plan.server_name == "8.8.8.8" &&
           plan.authority == "8.8.8.8:443");
    assert(plan.sni_strategy == SniStrategy::ip_connect_with_host_header);
    assert(plan.pinned && is_genuinely_pinned(plan));
    // IPv6 literal: bare host is the cert name, brackets only in authority.
    assert(plan_connect("https://[2606:4700:4700::1111]/file",
                        {"2606:4700:4700::1111"}, direct, plan));
    assert(plan.ok && plan.host_is_ip_literal &&
           plan.connect_address == "2606:4700:4700::1111" &&
           plan.server_name == "2606:4700:4700::1111" &&
           plan.authority == "[2606:4700:4700::1111]:443" &&
           is_genuinely_pinned(plan));
    // Sorted-first address is not the literal: cert name (the literal)
    // would not match the dialed IP, so this must not claim pinned.
    assert(plan_connect("https://8.8.8.8/file", {"8.8.8.8", "1.1.1.1"},
                        direct, plan));
    assert(plan.ok && plan.connect_address == "1.1.1.1" &&
           plan.server_name == "8.8.8.8" &&
           plan.sni_strategy == SniStrategy::custom_transport_required &&
           !plan.pinned && !is_genuinely_pinned(plan));
    // http IP-literal stays pinned to any validated address (no TLS name).
    assert(plan_connect("http://8.8.8.8/file", {"8.8.8.8", "1.1.1.1"},
                        direct, plan));
    assert(plan.ok && plan.pinned && is_genuinely_pinned(plan));

    // --- Proxy fail-closed for capture probes (proxied and unknown),
    //     even with a perfectly public answer; no usable target carried.
    for (const ProxyDnsDecision& denied : {proxied_probe, unknown_probe,
                                           ProxyDnsDecision{}}) {
        assert(!plan_connect("https://example.org/file", {"8.8.8.8"},
                             denied, plan, &reason));
        assert(!plan.ok && !plan.pinned && !is_genuinely_pinned(plan));
        assert(reason == NetworkReject::proxy_resolution_inapplicable);
        assert(plan.connect_address.empty() && plan.authority.empty() &&
               plan.server_name.empty() && !plan.endpoint.valid());
    }
    // Bypassed proxy is direct-equivalent and may plan (still unpinned
    // for https-by-hostname).
    ProxyDnsDecision bypassed = proxy_dns_decision(true, true, true);
    assert(plan_connect("https://example.org/file", {"8.8.8.8"},
                        bypassed, plan));
    assert(plan.ok && !plan.use_proxy && !plan.pinned);
    // Non-probe proxied plan: allowed, but honestly unpinned/proxied --
    // the proxy resolves remotely, so the local answer is not dialed.
    assert(plan_connect("http://example.org/file", {"8.8.8.8"},
                        proxied_other, plan));
    assert(plan.ok && plan.use_proxy && !plan.pinned &&
           !is_genuinely_pinned(plan) &&
           plan.sni_strategy == SniStrategy::hostname_connect);
    assert(plan_connect("https://example.org/file", {"8.8.8.8"},
                        proxied_other, plan));
    assert(plan.ok && plan.use_proxy && !plan.pinned &&
           plan.sni_strategy == SniStrategy::custom_transport_required);
    assert(plan_connect("https://8.8.8.8/file", {"8.8.8.8"},
                        proxied_other, plan));
    assert(plan.ok && plan.use_proxy && !plan.pinned &&
           !is_genuinely_pinned(plan));

    // --- DNS/target rejections flow through validate_public_target.
    assert(!plan_connect("https://example.org/file", {}, direct, plan,
                         &reason));
    assert(reason == NetworkReject::empty_dns && !plan.ok && !plan.pinned);
    assert(!plan_connect("https://example.org/file",
                         {"8.8.8.8", "192.168.1.1"}, direct, plan, &reason));
    assert(reason == NetworkReject::mixed_dns);
    assert(!plan_connect("https://example.org/file", {"192.168.1.1"},
                         direct, plan, &reason));
    assert(reason == NetworkReject::non_public_dns);
    assert(!plan_connect("https://example.org/file", {"not-an-ip"},
                         direct, plan, &reason));
    assert(reason == NetworkReject::invalid_dns_address);
    assert(!plan_connect("http://localhost/file", {"8.8.8.8"}, direct, plan,
                         &reason));
    assert(reason == NetworkReject::blocked_host);
    assert(!plan_connect("http://127.1/file", {"8.8.8.8"}, direct, plan,
                         &reason));
    assert(reason == NetworkReject::alternate_numeric_host);
    assert(!plan_connect("https://8.8.8.8/file", {"1.1.1.1"}, direct, plan,
                         &reason));
    assert(reason == NetworkReject::dns_address_mismatch);
    assert(!plan_connect("ftp://example.org/file", {"8.8.8.8"}, direct, plan,
                         &reason));
    assert(reason == NetworkReject::non_http_scheme);
    // Target validation precedes the proxy rule (HopLoop ordering): a
    // private answer under a proxied probe reports the DNS reason.
    assert(!plan_connect("https://example.org/file", {"10.0.0.1"},
                         proxied_probe, plan, &reason));
    assert(reason == NetworkReject::non_public_dns);

    // --- Endpoint form (e.g. a HopLoop target_endpoint) agrees.
    ResolvedEndpoint ep;
    assert(make_resolved_endpoint("http://example.org/file",
                                  {"8.8.8.8", "1.1.1.1"}, ep));
    ConnectPlan from_ep = plan_connect_endpoint(ep, direct);
    assert(from_ep.ok && from_ep.connect_address == "1.1.1.1" &&
           from_ep.pinned && is_genuinely_pinned(from_ep));
    assert(!plan_connect_endpoint(ep, proxied_probe, from_ep, &reason) &&
           reason == NetworkReject::proxy_resolution_inapplicable);
    assert(!plan_connect_endpoint(ResolvedEndpoint{}, direct, from_ep));

    // --- Deterministic choice is stable across duplicates/case noise.
    assert(plan_connect("https://example.org/file",
                        {" 8.8.8.8 ", "1.1.1.1", "8.8.8.8"}, direct, plan));
    assert(plan.connect_address == "1.1.1.1" &&
           plan.binding == "https://example.org:443|1.1.1.1,8.8.8.8");

    std::cout << "ok\n";
}
"""


class NativeCapturePinningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-capture-pinning-", dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "capture_pinning_fixture.cpp"
        source.write_text(CPP, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "capture_pinning_fixture.exe"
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

    def test_cpp_connect_plan_assertions(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_header_records_honest_strategy_names(self):
        text = (ROOT / "native" / "capture_parity.h").read_text(encoding="utf-8")
        for token in ("hostname_connect", "ip_connect_with_host_header",
                      "custom_transport_required", "is_genuinely_pinned",
                      "plan_connect", "connect_address"):
            self.assertIn(token, text)
        # The pre-existing no-socket/no-pinning wording must survive.
        self.assertIn("does not open sockets", text)

    def test_spike_doc_covers_all_options_and_current_sites(self):
        doc = (ROOT / "native" / "CAPTURE_PINNING_SPIKE.md").read_text(
            encoding="utf-8")
        for token in ("WinHttpConnect", "TOCTOU", "`Host` header", "SNI",
                      "Schannel", "CONNECT", "RESOLUTION_HOSTNAME",
                      "custom_transport_required"):
            self.assertIn(token, doc)
        main = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        # Every current WinHttpConnect-by-hostname site must be cited in
        # the spike by its current line number (derived dynamically so the
        # test tracks main.cpp edits instead of hardcoding stale lines).
        connect_lines = [str(index + 1) for index, line in
                         enumerate(main.splitlines()) if "WinHttpConnect" in line]
        if connect_lines:
            for marker in connect_lines:
                self.assertIn(marker, doc)
        else:
            # Every hostname connect migrated: the spike must say so
            # instead of citing a stale line number.
            self.assertIn("no `WinHttpConnect` call", doc)


if __name__ == "__main__":
    unittest.main()
