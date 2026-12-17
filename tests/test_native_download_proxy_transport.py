"""Isolated loopback proxy fixtures for the separate proxied download transport.

Compiles a harness against native/download_pinned_hop.h (which selects the
proxied_probe.h transport for a named-proxy route), mints throwaway certs with
the Git openssl CLI, and runs a small local HTTP proxy in front of local HTTP
and HTTPS origins. Everything is loopback; no system/user proxy setting or
trust store is read or changed.

Proves: https bytes are tunneled with CONNECT and the origin still sees the
original SNI/Host (certificate verified against the original name), http uses
absolute-form forwarding, the origin is never resolved by the client on a
proxied hop, a refusing/unreachable proxy is surfaced without a direct retry,
and a redirect to another origin opens a second CONNECT through the proxy.
"""

import pathlib
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:  # package discovery (-t .)
    from .test_native_pinned_probe import _find_openssl, _mint
except ImportError:  # direct execution / top-level discovery
    from test_native_pinned_probe import _find_openssl, _mint

ROOT = pathlib.Path(__file__).resolve().parents[1]
MARKER = b"PINNED_PROXY_OK"

HARNESS = r"""
#include "pinned_hop_fetch.h"
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
int main(int argc, char** argv) {
    if (argc != 7) return 2;
    std::string mode = argv[1], hostname = argv[2];
    unsigned port = static_cast<unsigned>(std::atoi(argv[3]));
    const char* der = argv[4];
    std::string proxy_host = argv[5];
    unsigned proxy_port = static_cast<unsigned>(std::atoi(argv[6]));
    const bool tls = !mode.ends_with("_http");
    pinned_hop_fetch::Request req;
    req.url = download_redirect::detail::wide(
        (tls ? "https://" : "http://") + hostname + ":" +
        std::to_string(port) + "/start");
    req.trusted_manual = !mode.starts_with("captured_");
    req.proxy_route = [&](HINTERNET, const std::wstring& url) {
        download_proxy_policy::RoutePlan route;
        route.url = download_redirect::detail::narrow(
            mode == "stale_http" ? req.url : url);
        route.kind = download_proxy_policy::RoutePlan::Kind::named_proxy;
        route.proxy.host = proxy_host;
        route.proxy.port = proxy_port;
        return route;
    };
    int resolutions = 0;
    req.resolve = [&](const std::string&, unsigned) {
        ++resolutions;
        return std::vector<std::string>{"127.0.0.1"};
    };
    req.options.timeouts = {4000, 4000, 6000};
    req.options.max_body_bytes = 1024 * 1024;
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
    std::printf("ok=%d\nrefused=%d\nrefusal=%s\nstatus=%u\nredirects=%llu\n"
                "resolutions=%d\nproxy=%s\nname=%s\nip=%s\nbody=%s\n",
                res.ok ? 1 : 0, res.refused ? 1 : 0, res.refusal.c_str(),
                status, static_cast<unsigned long long>(res.redirects),
                resolutions, res.transport.proxy_endpoint.c_str(),
                res.transport.server_name.c_str(),
                res.transport.connect_ip.c_str(), body.c_str());
    return 0;
}
"""


class _Origin:
    """Loopback HTTP(S) origin; paths select redirect / normal response."""

    def __init__(self, ssl_context=None):
        self.entries = []
        self.lock = threading.Lock()
        self.sni = None
        origin = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                entry = {"path": self.path, "host": self.headers.get("Host"),
                         "peer_ip": self.client_address[0], "sni": origin.sni}
                with origin.lock:
                    origin.entries.append(entry)
                if self.path == "/start" and origin.redirect_to:
                    self.send_response(302)
                    self.send_header("Location", origin.redirect_to)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(MARKER)))
                self.end_headers()
                self.wfile.write(MARKER)

            def log_message(self, *_args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.redirect_to = None
        if ssl_context is not None:
            def _sni(_sslobj, name, _initial):
                origin.sni = name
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
    def recorded(self):
        with self.lock:
            return [dict(e) for e in self.entries]


class _Proxy:
    """Minimal loopback HTTP proxy: CONNECT tunnel + absolute-form forwarding.

    The origin host is deliberately resolved HERE (to loopback) because that
    is the proxy's job in a proxied route; the download client must not.
    """

    def __init__(self, refuse=False):
        self.entries = []
        self.lock = threading.Lock()
        self.refuse = refuse
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=10)
        self._sock.close()

    @property
    def recorded(self):
        with self.lock:
            return [dict(e) for e in self.entries]

    def _record(self, entry):
        with self.lock:
            self.entries.append(entry)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        try:
            conn.settimeout(10)
            raw = b""
            while b"\r\n\r\n" not in raw and len(raw) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                raw += chunk
            head, rest = raw.split(b"\r\n\r\n", 1)
            lines = head.decode("iso-8859-1").split("\r\n")
            first = lines[0]
            if first.startswith("CONNECT "):
                target = first.split(" ")[1]
                self._record({"method": "CONNECT", "target": target})
                if self.refuse:
                    conn.sendall(b"HTTP/1.1 403 Forbidden\r\n"
                                 b"Content-Length: 0\r\n\r\n")
                    return
                port = int(target.rsplit(":", 1)[1])
                upstream = socket.create_connection(("127.0.0.1", port),
                                                    timeout=10)
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
                self._relay(conn, upstream)
            else:
                method, uri, version = first.split(" ")
                self._record({"method": method, "target": uri})
                if not uri.startswith("http://"):
                    conn.sendall(b"HTTP/1.1 400 Bad Request\r\n"
                                 b"Content-Length: 0\r\n\r\n")
                    return
                hostport, _, path = uri[7:].partition("/")
                host, _, port_text = hostport.partition(":")
                upstream = socket.create_connection(
                    ("127.0.0.1", int(port_text or "80")), timeout=10)
                rewritten = (f"{method} /{path} {version}\r\n"
                             + "\r\n".join(lines[1:]) + "\r\n\r\n")
                upstream.sendall(rewritten.encode("iso-8859-1") + rest)
                self._relay(conn, upstream)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _relay(client, upstream):
        def pump(src, dst):
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        thread = threading.Thread(target=pump, args=(upstream, client),
                                  daemon=True)
        thread.start()
        pump(client, upstream)
        thread.join(timeout=5)
        for sock in (client, upstream):
            try:
                sock.close()
            except OSError:
                pass


class ProxiedDownloadTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig, openssl = shutil.which("zig"), _find_openssl()
        if not zig or not openssl:
            raise unittest.SkipTest("zig and openssl required")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-ap-proxy-transport-",
            dir=isolated if isolated.is_dir() else None)
        path = pathlib.Path(cls.temp.name)
        source, cls.exe = path / "proxy_hop.cpp", path / "proxy_hop.exe"
        source.write_text(HARNESS, encoding="utf-8")
        build = subprocess.run(
            [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT / "native"),
             str(source), "-lwinhttp", "-lws2_32", "-lsecur32", "-lcrypt32",
             "-o", str(cls.exe)],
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

    def tls_origin(self, cert=None, key=None):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert or self.cert), str(key or self.key))
        origin = _Origin(ctx).start()
        self.addCleanup(origin.stop)
        return origin

    def plain_origin(self):
        origin = _Origin().start()
        self.addCleanup(origin.stop)
        return origin

    def proxy(self, refuse=False):
        proxy = _Proxy(refuse=refuse).start()
        self.addCleanup(proxy.stop)
        return proxy

    def run_hop(self, mode, origin, der="-", proxy=None, hostname="pinning.test"):
        proxy = proxy or self.proxy()
        proc = subprocess.run(
            [str(self.exe), mode, hostname, str(origin.port), str(der),
             "127.0.0.1", str(proxy.port)],
            capture_output=True, text=True, cwd=self.temp.name, timeout=40)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        data = dict(line.split("=", 1) for line in proc.stdout.splitlines()
                    if "=" in line)
        data["proxy_entries"] = proxy.recorded
        data["origin_entries"] = origin.recorded
        return data

    def test_https_connect_tunnel_keeps_origin_sni_and_host(self):
        origin = self.tls_origin()
        data = self.run_hop("proxy_https", origin, self.der)
        self.assertEqual(data["ok"], "1", data)
        self.assertEqual(data["body"], MARKER.decode())
        self.assertEqual(data["resolutions"], "0")  # client never resolves origin
        self.assertTrue(data["proxy"].startswith("127.0.0.1:"), data)
        self.assertEqual(len(data["proxy_entries"]), 1)
        self.assertEqual(data["proxy_entries"][0]["method"], "CONNECT")
        self.assertEqual(data["proxy_entries"][0]["target"],
                         f"pinning.test:{origin.port}")
        self.assertEqual(len(data["origin_entries"]), 1)
        self.assertEqual(data["origin_entries"][0]["sni"], "pinning.test")
        self.assertEqual(data["origin_entries"][0]["host"],
                         f"pinning.test:{origin.port}")

    def test_http_forward_proxy_keeps_origin_host(self):
        origin = self.plain_origin()
        data = self.run_hop("proxy_http", origin)
        self.assertEqual(data["ok"], "1", data)
        self.assertEqual(data["body"], MARKER.decode())
        self.assertEqual(data["resolutions"], "0")
        self.assertEqual(len(data["proxy_entries"]), 1)
        entry = data["proxy_entries"][0]
        self.assertEqual(entry["method"], "GET")
        self.assertEqual(entry["target"],
                         f"http://pinning.test:{origin.port}/start")
        self.assertEqual(len(data["origin_entries"]), 1)
        self.assertEqual(data["origin_entries"][0]["host"],
                         f"pinning.test:{origin.port}")

    def test_captures_never_delegate_origin_dns_to_a_proxy(self):
        for mode, origin in (("captured_http", self.plain_origin()),
                             ("captured_https", self.tls_origin())):
            for hostname in ("pinning.test", "127.0.0.1"):
                with self.subTest(mode=mode, hostname=hostname):
                    data = self.run_hop(mode, origin, self.der, hostname=hostname)
                    self.assertEqual(data["refusal"], "unsupported_proxy_route")
                    self.assertEqual(data["resolutions"], "0")
                    self.assertEqual(data["proxy_entries"], [])
                    self.assertEqual(data["origin_entries"], [])
                    self.assertEqual(data["body"], "")

    def test_proxy_redirect_requires_fresh_route_and_unambiguous_host(self):
        for mode, host in (("stale_http", "pinning.test"),
                           ("proxy_http", "2130706433")):
            with self.subTest(mode=mode, host=host):
                origin = self.plain_origin()
                origin.redirect_to = f"http://{host}:{origin.port}/final"
                data = self.run_hop(mode, origin)
                self.assertEqual(data["ok"], "0", data)
                self.assertEqual(data["resolutions"], "0")
                self.assertEqual(len(data["proxy_entries"]), 1)
                self.assertEqual([e["path"] for e in origin.recorded], ["/start"])
                self.assertEqual(data["body"], "")

    def test_wrong_origin_certificate_is_rejected_by_original_name(self):
        origin = self.tls_origin(self.wrong_cert, self.wrong_key)
        data = self.run_hop("proxy_https", origin, self.wrong_der)
        self.assertEqual(data["ok"], "0")
        self.assertIn(data["refusal"], ("cert_wrong_name",))
        # Tunnel was established to the proxy, but the origin never received
        # an HTTP request over the rejected certificate.
        self.assertEqual(len(data["proxy_entries"]), 1)
        self.assertEqual(data["origin_entries"], [])
        self.assertEqual(origin.sni, "pinning.test")

    def test_refusing_proxy_is_surfaced_without_direct_retry(self):
        origin = self.tls_origin()
        proxy = self.proxy(refuse=True)
        data = self.run_hop("proxy_https", origin, self.der, proxy)
        self.assertEqual(data["ok"], "0")
        self.assertEqual(data["refusal"], "proxy_refused")
        self.assertEqual(origin.recorded, [])  # no bypass to direct
        self.assertEqual(len(proxy.recorded), 1)

    def test_unreachable_proxy_fails_closed_without_direct_retry(self):
        origin = self.tls_origin()
        closed = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        closed.bind(("127.0.0.1", 0))
        dead_port = closed.getsockname()[1]
        closed.close()
        proxy = self.proxy()
        proxy.port = dead_port  # harness dials a closed port
        data = self.run_hop("proxy_https", origin, self.der, proxy)
        self.assertEqual(data["ok"], "0")
        self.assertEqual(data["refusal"], "proxy_connect_failed")
        self.assertEqual(origin.recorded, [])

    def test_redirect_to_another_origin_reconnects_through_proxy(self):
        second = self.tls_origin()
        first = self.tls_origin()
        first.redirect_to = f"https://pinning.test:{second.port}/final"
        proxy = self.proxy()
        data = self.run_hop("proxy_https", first, self.der, proxy)
        self.assertEqual(data["ok"], "1", data)
        self.assertEqual(data["redirects"], "1")
        self.assertEqual(data["body"], MARKER.decode())
        self.assertEqual(data["resolutions"], "0")
        connects = [e for e in proxy.recorded if e["method"] == "CONNECT"]
        self.assertEqual(len(connects), 2)
        self.assertEqual([e["target"] for e in connects],
                         [f"pinning.test:{first.port}",
                          f"pinning.test:{second.port}"])
        self.assertEqual(len(first.recorded), 1)
        self.assertEqual(len(second.recorded), 1)
        self.assertEqual(second.recorded[0]["sni"], "pinning.test")


if __name__ == "__main__":
    unittest.main()
