"""Isolated per-hop transport tests. Does NOT claim fetch_download is migrated."""
import pathlib
import shutil
import ssl
import subprocess
import tempfile
import unittest

try:  # package discovery (-t .)
    from .test_native_pinned_probe import _RecordingServer, _find_openssl, _mint
except ImportError:  # direct execution / top-level discovery
    from test_native_pinned_probe import _RecordingServer, _find_openssl, _mint

ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "download_pinned_hop.h"
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
int main(int argc, char** argv) {
    if (argc != 7) return 2;
    std::string mode = argv[1], hostname = argv[2];
    unsigned port = static_cast<unsigned>(std::atoi(argv[3]));
    download_pinned_hop::Request req;
    req.url = download_redirect::detail::wide(
        (mode == "https" || mode == "wrong_name" ? "https://" : "http://") +
        hostname + ":" + std::to_string(port) + "/chunked");
    req.trusted_manual = mode != "public";
    req.proxy_route_direct = [&](HINTERNET, const std::wstring&) {
        return mode != "proxy";
    };
    int resolutions = 0, header_calls = 0, body_calls = 0;
    std::string body;
    req.resolve = [&](const std::string& host, unsigned) {
        ++resolutions;
        if (host != hostname) return std::vector<std::string>{};
        if (mode == "mixed") return std::vector<std::string>{"127.0.0.1", "not-an-ip"};
        if (mode == "rebind" && resolutions == 2)
            return std::vector<std::string>{"not-an-ip", "127.0.0.1"};
        return std::vector<std::string>{"127.0.0.1"};
    };
    req.headers = {{L"Range", L"bytes=0-10"}, {L"If-Range", L"\"v1\""}};
    req.on_headers = [&](unsigned status, const auto&) {
        ++header_calls;
        return status == 200 && mode != "reject_headers";
    };
    req.on_body = [&](const char* data, std::size_t n) {
        ++body_calls;
        body.append(data, n);
        return mode != "reject_body";
    };
    req.options.max_body_bytes = 1024 * 1024;
    req.options.timeouts = {3000, 3000, 3000};
    std::atomic<bool> stop{mode == "cancel"};
    req.options.stop_flag = &stop;
    PCCERT_CONTEXT cert = nullptr;
    HCERTSTORE store = nullptr;
    if (mode == "https" || mode == "wrong_name") {
        FILE* f = fopen(argv[4], "rb");
        if (!f) return 3;
        std::vector<unsigned char> bytes(8192);
        std::size_t len = fread(bytes.data(), 1, bytes.size(), f);
        fclose(f);
        cert = CertCreateCertificateContext(X509_ASN_ENCODING, bytes.data(),
                                             static_cast<DWORD>(len));
        store = CertOpenStore(CERT_STORE_PROV_MEMORY, 0, 0,
                              CERT_STORE_CREATE_NEW_FLAG, nullptr);
        if (!cert || !store ||
            !CertAddCertificateContextToStore(store, cert,
                                               CERT_STORE_ADD_ALWAYS, nullptr))
            return 4;
        req.options.extra_root_store = store;
    }
    auto res = download_pinned_hop::fetch(req);
    if (mode == "rebind") {
        auto second = download_pinned_hop::fetch(req);
        std::printf("first=%s\n", pinned_probe::outcome_name(res.transport.outcome));
        res = second;
    }
    if (cert) CertFreeCertificateContext(cert);
    if (store) CertCloseStore(store, 0);
    std::printf("outcome=%s\nrefusal=%s\nnetwork=%s\nip=%s\nname=%s\n"
                "status=%u\nheaders=%d\nbody_calls=%d\nbody=%s\n"
                "resolutions=%d\n",
                pinned_probe::outcome_name(res.transport.outcome),
                res.refusal.c_str(),
                capture_parity::network_reject_name(res.network_reject),
                res.transport.connect_ip.c_str(),
                res.transport.server_name.c_str(),
                res.transport.http_status, header_calls, body_calls,
                body.c_str(), resolutions);
    return 0;
}
"""


class PinnedHopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig, openssl = shutil.which("zig"), _find_openssl()
        if not zig or not openssl:
            raise unittest.SkipTest("zig and openssl required")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-ap-pinned-hop-",
            dir=isolated if isolated.is_dir() else None)
        path = pathlib.Path(cls.temp.name)
        source, cls.exe = path / "hop.cpp", path / "hop.exe"
        source.write_text(HARNESS, encoding="utf-8")
        build = subprocess.run(
            [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT / "native"),
             str(source), "-lwinhttp", "-lws2_32", "-lsecur32",
             "-lcrypt32", "-o", str(cls.exe)],
            capture_output=True, text=True, cwd=path, timeout=360)
        if build.returncode:
            cls.temp.cleanup()
            raise AssertionError(build.stderr)
        cls.cert, cls.key, cls.der = _mint(openssl, path, "good", "pinning.test")
        cls.wrong_cert, cls.wrong_key, cls.wrong_der = _mint(
            openssl, path, "wrong", "other.test")
        cls.plain = _RecordingServer().start()
        def tls(cert, key):
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            return _RecordingServer(ctx).start()
        cls.secure = tls(cls.cert, cls.key)
        cls.wrong = tls(cls.wrong_cert, cls.wrong_key)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.plain, cls.secure, cls.wrong):
            server.stop()
        cls.temp.cleanup()

    def run_hop(self, mode, server, der="-", name="pinning.test"):
        before = len(server)
        proc = subprocess.run(
            [str(self.exe), mode, name, str(server.port), str(der), "-", "-"],
            capture_output=True, text=True, cwd=self.temp.name, timeout=25)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = dict(line.split("=", 1) for line in proc.stdout.splitlines()
                    if "=" in line)
        return data, server.since(before)

    def test_http_pinned_stream(self):
        data, entries = self.run_hop("http", self.plain)
        self.assertEqual((data["outcome"], data["ip"], data["name"]),
                         ("ok", "127.0.0.1", "pinning.test"))
        self.assertEqual(data["body"], "PINNED_PROBE_OK")
        self.assertEqual(data["resolutions"], "1")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["host_header"], f"pinning.test:{self.plain.port}")
        self.assertEqual(entries[0]["peer_ip"], "127.0.0.1")

    def test_proxy_and_mixed_answer_refuse_before_connect(self):
        for mode, reason in (("proxy", "unsupported_proxy_route"),
                             ("mixed", "invalid_dns_address"),
                             ("public", "non_public_dns")):
            with self.subTest(mode=mode):
                data, entries = self.run_hop(mode, self.plain)
                self.assertEqual(data["refusal"], reason)
                self.assertEqual(entries, [])
                self.assertEqual(data["resolutions"], "0" if mode == "proxy" else "1")

    def test_https_sni_and_wrong_name(self):
        data, entries = self.run_hop("https", self.secure, self.der)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(entries[0]["sni"], "pinning.test")
        self.assertEqual(entries[0]["host_header"], f"pinning.test:{self.secure.port}")
        data, entries = self.run_hop("wrong_name", self.wrong, self.wrong_der)
        self.assertEqual(data["outcome"], "cert_wrong_name")
        self.assertEqual(entries[0]["sni"], "pinning.test")
        self.assertFalse(entries[0]["request_received"])
        self.assertEqual(data["body_calls"], "0")

    def test_rebind_simulation_checks_fresh_full_set_each_attempt(self):
        data, entries = self.run_hop("rebind", self.plain)
        self.assertEqual(data["first"], "ok")
        self.assertEqual(data["refusal"], "invalid_dns_address")
        self.assertEqual(data["resolutions"], "2")
        self.assertEqual(len(entries), 1)  # second attempt must not reuse first IP

    def test_callback_refusal_and_cancel(self):
        for mode, expected in (("reject_headers", "callback_failed"),
                               ("reject_body", "callback_failed"),
                               ("cancel", "cancelled")):
            with self.subTest(mode=mode):
                data, _ = self.run_hop(mode, self.plain)
                self.assertEqual(data["outcome"], expected)
                if mode != "reject_body":
                    self.assertEqual(data["body_calls"], "0")


if __name__ == "__main__":
    unittest.main()
