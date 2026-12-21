"""Isolated tests for native/pinned_hop_fetch.h (manual hops + provenance).

Compiles a small harness with zig c++, mints throwaway certificates with the
Git openssl CLI (never touches a system/user trust store), and drives real
loopback HTTP/HTTPS servers that record the peer IP, Host, Referer, Range and
TLS SNI. Covers: peer-IP-visible pinned GET, captured-private refusal,
manual-LAN allowance, same- and cross-origin redirects, https->http
downgrade refusal, wrong TLS name before any HTTP byte, and the body cap.
"""
import pathlib
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:  # package discovery (-t .)
    from .test_native_pinned_probe import _find_openssl, _mint
except ImportError:  # direct execution / top-level discovery
    from test_native_pinned_probe import _find_openssl, _mint

ROOT = pathlib.Path(__file__).resolve().parents[1]
MARKER = b"PINNED_HOP_OK"

HARNESS = r"""
#include "pinned_hop_fetch.h"
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
int main(int argc, char** argv) {
    if (argc != 5) return 2;
    std::string mode = argv[1], hostname = argv[2];
    unsigned port = static_cast<unsigned>(std::atoi(argv[3]));
    const char* der = argv[4];
    const bool tls = mode == "https" || mode == "wrong_name" || mode == "downgrade";
    pinned_hop_fetch::Request req;
    req.url = download_redirect::detail::wide(
        (tls ? "https://" : "http://") + hostname + ":" +
        std::to_string(port) + (mode == "cap" ? "/large" : "/start"));
    // Only "captured" models a non-manual origin; every other mode is an
    // explicitly user-entered target (LAN allowed).
    req.trusted_manual = mode != "captured";
    req.referer = download_redirect::detail::wide(
        "http://" + hostname + ":" + std::to_string(port) + "/ref");
    req.headers = {{L"Range", L"bytes=0-15"}};
    req.proxy_route_direct = [&](HINTERNET, const std::wstring&) { return true; };
    int resolutions = 0;
    req.resolve = [&](const std::string& host, unsigned) {
        ++resolutions;
        if (host != hostname) return std::vector<std::string>{};
        return std::vector<std::string>{"127.0.0.1"};
    };
    req.options.timeouts = {3000, 3000, 3000};
    req.options.max_body_bytes = mode == "cap" ? 1024 : 1024 * 1024;
    unsigned status = 0;
    req.on_headers = [&](unsigned code, const auto&) {
        status = code;
        return code == 200;
    };
    std::string body;
    req.on_body = [&](const char* data, std::size_t n) {
        body.append(data, n);
        return true;
    };
    HCERTSTORE store = nullptr;
    PCCERT_CONTEXT cert = nullptr;
    if (tls) {
        FILE* f = fopen(der, "rb");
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
    auto res = pinned_hop_fetch::fetch(req);
    if (cert) CertFreeCertificateContext(cert);
    if (store) CertCloseStore(store, 0);
    std::printf("outcome=%s\nrefusal=%s\nstatus=%u\nredirects=%llu\n"
                "resolutions=%d\nfinal_url=%s\nbody_size=%llu\nbody=%s\n"
                "ip=%s\nname=%s\n",
                res.ok ? "ok" : "failed", res.refusal.c_str(), status,
                static_cast<unsigned long long>(res.redirects), resolutions,
                download_redirect::detail::narrow(res.final_url).c_str(),
                static_cast<unsigned long long>(body.size()), body.c_str(),
                res.transport.connect_ip.c_str(),
                res.transport.server_name.c_str());
    return 0;
}
"""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        server = self.server
        entry = {
            "peer_ip": self.client_address[0],
            "path": self.path,
            "host": self.headers.get("Host"),
            "referer": self.headers.get("Referer"),
            "range": self.headers.get("Range"),
            "sni": server.sni_box.get("name"),
        }
        with server.lock:
            server.entries.append(entry)
        if self.path == "/start" and server.redirect_to:
            self.send_response(302)
            self.send_header("Location", server.redirect_to)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        body = b"L" * (3 * 1024 * 1024) if self.path == "/large" else MARKER
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_args):
        pass


class _HopServer:
    def __init__(self, ssl_context=None, redirect_to=None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.entries = []
        self.httpd.lock = threading.Lock()
        self.httpd.redirect_to = redirect_to
        self.httpd.sni_box = {}
        if ssl_context is not None:
            def _sni(_sslobj, name, _initial):
                self.httpd.sni_box["name"] = name
            ssl_context.sni_callback = _sni
            self.httpd.socket = ssl_context.wrap_socket(
                self.httpd.socket, server_side=True)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=10)

    @property
    def port(self):
        return self.httpd.server_port

    @property
    def entries(self):
        with self.httpd.lock:
            return [dict(e) for e in self.httpd.entries]


class _FragmentingRelay:
    """TCP relay that forwards the server->client direction in tiny chunks.

    A real CDN/TCP flight arrives split across recv() calls. The pinned
    transport must feed Schannel whole TLS records and retain the unconsumed
    tail; without that, the second InitializeSecurityContext call starts
    mid-record and fails with SEC_E_INVALID_PARAMETER.
    """

    def __init__(self, target_port, fragment=100, delay=0.001):
        self.target_port = target_port
        self.fragment = fragment
        self.delay = delay
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.stopping = threading.Event()
        self.conns = []
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _serve(self):
        while not self.stopping.is_set():
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            upstream = socket.create_connection(("127.0.0.1", self.target_port))
            self.conns += [client, upstream]
            threading.Thread(target=self._pump, args=(client, upstream, False),
                             daemon=True).start()
            threading.Thread(target=self._pump, args=(upstream, client, True),
                             daemon=True).start()

    def _pump(self, src, dst, fragment):
        try:
            while True:
                data = src.recv(4096)
                if not data:
                    break
                if fragment:
                    for index in range(0, len(data), self.fragment):
                        dst.sendall(data[index:index + self.fragment])
                        time.sleep(self.delay)
                else:
                    dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def stop(self):
        self.stopping.set()
        try:
            self.sock.close()
        except OSError:
            pass
        for conn in self.conns:
            try:
                conn.close()
            except OSError:
                pass


class PinnedHopFetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig, openssl = shutil.which("zig"), _find_openssl()
        if not zig or not openssl:
            raise unittest.SkipTest("zig and openssl required")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-ap-hop-fetch-",
            dir=isolated if isolated.is_dir() else None)
        path = pathlib.Path(cls.temp.name)
        source, cls.exe = path / "hop_fetch.cpp", path / "hop_fetch.exe"
        source.write_text(HARNESS, encoding="utf-8")
        build = subprocess.run(
            [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT / "native"),
             str(source), "-lwinhttp", "-lws2_32", "-lsecur32",
             "-lcrypt32", "-o", str(cls.exe)],
            capture_output=True, text=True, cwd=path, timeout=360)
        if build.returncode:
            cls.temp.cleanup()
            raise AssertionError(build.stderr)
        cls.cert, cls.key, cls.der = _mint(
            openssl, path, "good", "pinning.test")
        cls.wrong_cert, cls.wrong_key, cls.wrong_der = _mint(
            openssl, path, "wrong", "other.test")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def server(self, tls=False, cert=None, key=None, redirect_to=None):
        ctx = None
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
        server = _HopServer(ctx, redirect_to).start()
        self.addCleanup(server.stop)
        return server

    def run_hop(self, mode, server, der="-", name="pinning.test"):
        proc = subprocess.run(
            [str(self.exe), mode, name, str(server.port), str(der)],
            capture_output=True, text=True, cwd=self.temp.name, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        return dict(line.split("=", 1) for line in proc.stdout.splitlines()
                    if "=" in line)

    def test_peer_ip_visible_and_manual_lan_allowed(self):
        server = self.server()
        data = self.run_hop("http", server)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(data["ip"], "127.0.0.1")
        self.assertEqual(data["body"], MARKER.decode())
        entries = server.entries
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["peer_ip"], "127.0.0.1")
        self.assertEqual(entries[0]["host"], f"pinning.test:{server.port}")
        self.assertEqual(entries[0]["range"], "bytes=0-15")
        self.assertEqual(entries[0]["referer"],
                         f"http://pinning.test:{server.port}/ref")

    def test_captured_private_is_refused_before_connect(self):
        server = self.server()
        data = self.run_hop("captured", server)
        self.assertNotEqual(data["outcome"], "ok")
        self.assertEqual(data["refusal"], "non_public_dns")
        self.assertEqual(server.entries, [])

    def test_same_origin_redirect_keeps_referer(self):
        server = self.server()
        server.httpd.redirect_to = f"/final"
        data = self.run_hop("redirect_same", server)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(data["redirects"], "1")
        self.assertTrue(data["final_url"].endswith("/final"))
        entries = server.entries
        self.assertEqual([e["path"] for e in entries], ["/start", "/final"])
        self.assertTrue(all(e["peer_ip"] == "127.0.0.1" for e in entries))
        self.assertEqual(entries[1]["referer"],
                         f"http://pinning.test:{server.port}/ref")

    def test_cross_origin_redirect_drops_referer_and_revalidates(self):
        first = self.server()
        second = self.server()
        first.httpd.redirect_to = f"http://pinning.test:{second.port}/final"
        data = self.run_hop("redirect_cross", first)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(data["redirects"], "1")
        self.assertEqual(len(first.entries), 1)
        self.assertEqual(len(second.entries), 1)
        self.assertEqual(second.entries[0]["peer_ip"], "127.0.0.1")
        self.assertIsNone(second.entries[0]["referer"])

    def test_fragmented_tls_server_flight(self):
        # The real CDN flight arrives split across recv() calls; the pinned
        # handshake must reassemble it instead of dropping the pending input.
        secure = self.server(tls=True, cert=self.cert, key=self.key)
        relay = _FragmentingRelay(secure.port).start()
        self.addCleanup(relay.stop)
        data = self.run_hop("https", relay, self.der)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(data["body"], MARKER.decode())

    def test_https_sni_and_wrong_name_before_http(self):
        good = self.server(tls=True, cert=self.cert, key=self.key)
        data = self.run_hop("https", good, self.der)
        self.assertEqual(data["outcome"], "ok")
        self.assertEqual(good.entries[0]["sni"], "pinning.test")
        wrong = self.server(tls=True, cert=self.wrong_cert, key=self.wrong_key)
        data = self.run_hop("wrong_name", wrong, self.wrong_der)
        self.assertNotEqual(data["outcome"], "ok")
        # The handshake reached certificate validation with the caller-chosen
        # name, and no HTTP request was sent.
        self.assertEqual(wrong.httpd.sni_box.get("name"), "pinning.test")
        self.assertEqual(wrong.entries, [])

    def test_https_to_http_redirect_is_rejected(self):
        plain = self.server()
        secure = self.server(tls=True, cert=self.cert, key=self.key,
                             redirect_to=f"http://pinning.test:{plain.port}/final")
        data = self.run_hop("downgrade", secure, self.der)
        self.assertNotEqual(data["outcome"], "ok")
        self.assertEqual(data["refusal"], "https_downgrade")
        self.assertEqual(plain.entries, [])

    def test_body_cap_is_enforced(self):
        server = self.server()
        data = self.run_hop("cap", server)
        self.assertNotEqual(data["outcome"], "ok")
        self.assertLessEqual(int(data["body_size"]), 1024)


if __name__ == "__main__":
    unittest.main()
