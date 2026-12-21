"""Empirical tests for native/pinned_probe.h (raw sockets + Schannel).

Compiles a small harness against pinned_probe.h with zig c++, mints
throwaway local certificates with the Git openssl CLI (never touches any
system/user trust store), and drives the probe against 127.0.0.1 Python
servers that record peer IP, TLS SNI (via the ``ssl`` sni_callback) and
the HTTP Host header.

Trust design under test: the fixture certificates are self-signed and
untrusted by Schannel's system roots. The harness can hand the probe a
caller-owned MEMORY cert store holding one fixture certificate
(CertOpenStore(CERT_STORE_PROV_MEMORY) + CertAddCertificateContextToStore
in the harness only). pinned_probe then uses
SCH_CRED_MANUAL_CRED_VALIDATION and validates the presented chain itself
(CertGetCertificateChain against that store + CERT_CHAIN_POLICY_SSL for
the target name) before sending any application data. No certificate is
ever added to a system or user store anywhere in this file or header.

Case map (see CAPTURE_PINNING_SPIKE.md prototype-outcome section):
  http   IP-literal connect + explicit Host (Option-2 proven path),
         content-length / chunked / close-delimited bodies, body cap.
  https  trusted-via-memory-store success (SNI + Host asserted),
         untrusted fail-closed, wrong-name fail-closed, expired
         fail-closed — each with the server-side SNI as evidence that
         the handshake reached certificate validation with the
         caller-chosen name while dialing 127.0.0.1.
  refuse empty server_name, hostname connect target, use_proxy=true,
         pre-set and mid-recv cancellation, recv timeout, ALPN opt-in.
"""

import base64
import datetime
import pathlib
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TEST_HOSTNAME = "pinning.test"
CONNECT_IP = "127.0.0.1"
MARKER = b"PINNED_PROBE_OK"
CERT_OUTCOMES = {"cert_expired", "cert_wrong_name", "cert_untrusted",
                 "cert_revoked", "cert_invalid"}

HARNESS_CPP = r"""
#include "pinned_probe.h"
#include <atomic>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

static std::string B64Exact(const std::string& in) {
    static const char* t = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    for (size_t i = 0; i < in.size(); i += 3) {
        unsigned a = (unsigned char)in[i];
        unsigned b = i + 1 < in.size() ? (unsigned char)in[i + 1] : 0;
        unsigned c = i + 2 < in.size() ? (unsigned char)in[i + 2] : 0;
        unsigned n = (a << 16) | (b << 8) | c;
        out += t[(n >> 18) & 63]; out += t[(n >> 12) & 63];
        out += (i + 1 < in.size()) ? t[(n >> 6) & 63] : '=';
        out += (i + 2 < in.size()) ? t[n & 63] : '=';
    }
    return out;
}

static std::vector<unsigned char> ReadFile(const char* path) {
    FILE* f = fopen(path, "rb");
    std::vector<unsigned char> data;
    if (!f) return data;
    unsigned char buf[4096]; size_t n;
    while ((n = fread(buf, 1, sizeof(buf), f)) > 0) data.insert(data.end(), buf, buf + n);
    fclose(f);
    return data;
}

int main(int argc, char* argv[]) {
    if (argc >= 2 && std::strcmp(argv[1], "unit") == 0) {
        using namespace pinned_probe;
        std::printf("cls_wrong=%s\n", cert_class_from_schannel_status(SEC_E_WRONG_PRINCIPAL).c_str());
        std::printf("cls_expired=%s\n", cert_class_from_schannel_status(SEC_E_CERT_EXPIRED).c_str());
        std::printf("cls_untrusted=%s\n", cert_class_from_schannel_status(SEC_E_UNTRUSTED_ROOT).c_str());
        std::printf("cls_cn=%s\n", cert_class_from_chain_error(DWORD(CERT_E_CN_NO_MATCH)).c_str());
        std::printf("cls_root=%s\n", cert_class_from_chain_error(DWORD(CERT_E_UNTRUSTEDROOT)).c_str());
        std::printf("cls_chain_expired=%s\n", cert_class_from_chain_error(DWORD(CERT_E_EXPIRED)).c_str());
        std::printf("cls_trust_root=%s\n", cert_class_from_chain_error(CERT_TRUST_IS_UNTRUSTED_ROOT).c_str());
        std::printf("outcome_wrong_name=%s\n", outcome_name(outcome_for_cert_class("wrong_name")));
        return 0;
    }
    if (argc != 14 && argc != 15) {
        std::fprintf(stderr, "usage: harness <http|https> <ip> <server_name|-> <authority> <port> <path> <timeout_ms> <max_body> <alpn> <extra_der|-> <use_proxy> <cancel_after_ms> <headers|->\n");
        return 2;
    }
    using namespace pinned_probe;
    bool https = std::strcmp(argv[1], "https") == 0;
    std::string ip = argv[2];
    std::string server_name = std::strcmp(argv[3], "-") == 0 ? "" : argv[3];
    std::string authority = argv[4];
    unsigned port = (unsigned)atoi(argv[5]);
    std::string path = argv[6];
    int timeout_ms = atoi(argv[7]);
    size_t max_body = (size_t)atoll(argv[8]);
    bool alpn = std::strcmp(argv[9], "1") == 0;
    std::string extra_der = argv[10];
    bool use_proxy = std::strcmp(argv[11], "1") == 0;
    int cancel_after_ms = atoi(argv[12]);
    std::map<std::string, std::string> headers;
    if (std::strcmp(argv[13], "-") != 0) {
        std::string spec = argv[13];
        size_t pos = 0;
        while (pos < spec.size()) {
            size_t semi = spec.find(';', pos);
            std::string pair = spec.substr(pos, semi == std::string::npos ? semi : semi - pos);
            size_t eq = pair.find('=');
            if (eq != std::string::npos) headers[pair.substr(0, eq)] = pair.substr(eq + 1);
            if (semi == std::string::npos) break;
            pos = semi + 1;
        }
    }

    HCERTSTORE store = nullptr;
    PCCERT_CONTEXT root_ctx = nullptr;
    if (extra_der != "-") {
        std::vector<unsigned char> der = ReadFile(extra_der.c_str());
        root_ctx = CertCreateCertificateContext(
            X509_ASN_ENCODING | PKCS_7_ASN_ENCODING, der.data(),
            (DWORD)der.size());
        store = CertOpenStore(CERT_STORE_PROV_MEMORY, 0, 0,
                              CERT_STORE_CREATE_NEW_FLAG, nullptr);
        if (root_ctx && store) {
            CertAddCertificateContextToStore(store, root_ctx,
                                             CERT_STORE_ADD_ALWAYS, nullptr);
        } else {
            std::printf("outcome=invalid_argument\nfailed_stage=validate\n");
            return 0;
        }
    }

    Options opts;
    opts.max_body_bytes = max_body;
    std::string stream_mode = argc == 15 ? argv[14] : "none";
    size_t streamed_bytes = 0, streamed_chunks = 0;
    if (stream_mode != "none") {
        opts.on_headers = [&](unsigned status, const auto&) {
            return stream_mode != "reject_headers" && status == 200;
        };
        opts.on_body = [&](const char*, size_t n) {
            streamed_bytes += n;
            ++streamed_chunks;
            return stream_mode != "reject_body";
        };
    }
    opts.request_alpn_http11 = alpn;
    opts.extra_root_store = store;
    opts.use_proxy = use_proxy;
    opts.direct_only_attested = true;
    Timeouts timeouts{timeout_ms, timeout_ms, timeout_ms};

    std::atomic<bool> stop{false};
    std::thread canceller;
    if (cancel_after_ms > 0) {
        canceller = std::thread([&stop, cancel_after_ms]() {
            std::this_thread::sleep_for(std::chrono::milliseconds(cancel_after_ms));
            stop.store(true);
        });
    } else if (cancel_after_ms < 0) {
        stop.store(true);
    }

    Result res = https
        ? pinned_https_get(ip, server_name, authority, port, path, headers, timeouts, &stop, opts)
        : pinned_http_get(ip, authority, port, path, headers, timeouts, &stop, opts);

    if (canceller.joinable()) canceller.join();
    if (root_ctx) CertFreeCertificateContext(root_ctx);
    if (store) CertCloseStore(store, 0);

    std::printf("outcome=%s\n", outcome_name(res.outcome));
    std::printf("failed_stage=%s\n", res.failed_stage.empty() ? "(none)" : res.failed_stage.c_str());
    std::printf("http_status=%u\n", res.http_status);
    std::printf("cert_class=%s\n", res.cert_class.empty() ? "(none)" : res.cert_class.c_str());
    std::printf("cert_status_bits=%lu\n", (unsigned long)res.cert_status_bits);
    std::printf("sc_error=0x%08lx\n", (unsigned long)res.sc_error);
    std::printf("win32_error=%lu\n", (unsigned long)res.win32_error);
    std::printf("wsa_error=%d\n", res.wsa_error);
    std::printf("alpn_offered=%s\n", res.alpn_offered.empty() ? "(none)" : res.alpn_offered.c_str());
    std::printf("alpn_negotiated=%s\n", res.alpn_negotiated.empty() ? "(none)" : res.alpn_negotiated.c_str());
    std::printf("response_complete=%d\n", res.response_complete ? 1 : 0);
    std::printf("truncated=%d\n", res.truncated ? 1 : 0);
    std::printf("body_len=%zu\n", res.body.size());
    std::printf("streamed_bytes=%zu\n", streamed_bytes);
    std::printf("streamed_chunks=%zu\n", streamed_chunks);
    std::printf("body_marker=%d\n", res.body.find("PINNED_PROBE_OK") != std::string::npos ? 1 : 0);
    std::printf("body_b64=%s\n", B64Exact(res.body).c_str());
    for (const auto& [k, v] : res.headers)
        std::printf("header.%s=%s\n", k.c_str(), v.c_str());
    std::fflush(stdout);
    return 0;
}
"""


def _find_openssl():
    found = shutil.which("openssl")
    if found:
        return found
    candidate = pathlib.Path(r"C:\Program Files\Git\usr\bin\openssl.exe")
    if candidate.is_file():
        return str(candidate)
    return None


def _mint(openssl, tmp, label, cn, expired=False, san=None):
    """Mint a self-signed cert + DER form in tmp.

    `san` defaults to DNS:<cn>; pass e.g. "IP:::1" for an IPv6 literal cert.
    """
    cert = pathlib.Path(tmp) / f"{label}.crt.pem"
    key = pathlib.Path(tmp) / f"{label}.key.pem"
    der = pathlib.Path(tmp) / f"{label}.crt.der"
    args = [openssl, "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key), "-out", str(cert), "-nodes",
            "-subj", f"/CN={cn}", "-addext",
            f"subjectAltName={san or ('DNS:' + cn)}"]
    if expired:
        now = datetime.datetime.now(datetime.timezone.utc)
        fmt = "%Y%m%d%H%M%SZ"
        args += ["-not_before", (now - datetime.timedelta(days=2)).strftime(fmt),
                 "-not_after", (now - datetime.timedelta(days=1)).strftime(fmt)]
    else:
        args += ["-days", "2"]
    run = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if run.returncode != 0:
        raise RuntimeError(f"mint {label} failed: {run.stderr}")
    run = subprocess.run([openssl, "x509", "-in", str(cert),
                          "-outform", "DER", "-out", str(der)],
                         capture_output=True, text=True, timeout=30)
    if run.returncode != 0:
        raise RuntimeError(f"der {label} failed: {run.stderr}")
    return cert, key, der


class _RecordingServer:
    """Sequential loopback server; paths select framing behaviour."""

    def __init__(self, ssl_context=None, host=CONNECT_IP):
        self.entries = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.host = host
        self._family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self._sock = socket.socket(self._family, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if self._family == socket.AF_INET6:
            self._sock.bind((host, 0, 0, 0))
        else:
            self._sock.bind((host, 0))
        self._sock.listen(8)
        self._sock.settimeout(0.5)
        self.port = self._sock.getsockname()[1]
        self._ctx = ssl_context
        self._current = None
        if ssl_context is not None:
            def _sni(sslobj, server_name, _initial):
                with self._lock:
                    if self._current is not None:
                        self._current["sni"] = server_name
            ssl_context.sni_callback = _sni
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=10)
        self._sock.close()

    def __len__(self):
        with self._lock:
            return len(self.entries)

    def since(self, index):
        with self._lock:
            return [dict(e) for e in self.entries[index:]]

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._handle(conn, addr)

    def _handle(self, conn, addr):
        entry = {"peer_ip": addr[0], "peer_port": addr[1], "sni": None,
                 "request_line": None, "host_header": None,
                 "handshake_error": None, "request_received": False}
        with self._lock:
            self.entries.append(entry)
            self._current = entry
        try:
            conn.settimeout(10)
            if self._ctx is not None:
                conn = self._ctx.wrap_socket(conn, server_side=True)
            raw = b""
            while b"\r\n\r\n" not in raw and len(raw) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                raw += chunk
            if raw:
                text = raw.decode("iso-8859-1", "replace")
                lines = text.split("\r\n")
                entry["request_line"] = lines[0] if lines else None
                entry["request_received"] = True
                for line in lines[1:]:
                    if line.lower().startswith("host:"):
                        entry["host_header"] = line.split(":", 1)[1].strip()
                path = lines[0].split(" ")[1] if len(lines[0].split(" ")) > 1 else ""
                if path == "/slow":
                    time.sleep(3)
                body = (b"L" * (2 * 1024 * 1024 + 7)
                        if path == "/large" else MARKER + b"\n")
                if path == "/chunked":
                    part1, part2 = body[:5], body[5:]
                    response = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                        b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                        + f"{len(part1):x}\r\n".encode() + part1 + b"\r\n"
                        + f"{len(part2):X};ext=1\r\n".encode() + part2 + b"\r\n"
                        b"0\r\nX-Trailer: done\r\n\r\n")
                elif path == "/close":
                    response = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                                b"Connection: close\r\n\r\n" + body)
                else:
                    response = (b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                                b"Content-Length: " +
                                str(len(body)).encode() +
                                b"\r\nConnection: close\r\n\r\n" + body)
                conn.sendall(response)
        except (ssl.SSLError, OSError) as exc:
            entry["handshake_error"] = f"{type(exc).__name__}: {exc}"
        finally:
            self._current = None
            try:
                conn.close()
            except OSError:
                pass


def _parse_kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


class NativePinnedProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        cls.openssl = _find_openssl()
        if not cls.openssl:
            raise unittest.SkipTest("no openssl CLI for fixture certs")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-pinned-probe-", dir=isolated if isolated.is_dir() else None)
        tmp = pathlib.Path(cls.temp.name)
        source = tmp / "pinned_probe_harness.cpp"
        source.write_text(HARNESS_CPP, encoding="utf-8")
        cls.exe = tmp / "pinned_probe_harness.exe"
        compiled = subprocess.run(
            [zig, "c++", "-std=c++17", "-O0", "-Wall", "-Wextra",
             "-I", str(ROOT / "native"), str(source), "-o", str(cls.exe),
             "-lws2_32", "-lsecur32", "-lcrypt32"],
            capture_output=True, text=True, timeout=300, cwd=cls.temp.name)
        if compiled.returncode:
            cls.temp.cleanup()
            raise AssertionError(compiled.stderr)

        cls.good_cert, cls.good_key, cls.good_der = _mint(
            cls.openssl, cls.temp.name, "good", TEST_HOSTNAME)
        cls.wrong_cert, cls.wrong_key, cls.wrong_der = _mint(
            cls.openssl, cls.temp.name, "wrong", "other.test")
        try:
            cls.expired_cert, cls.expired_key, cls.expired_der = _mint(
                cls.openssl, cls.temp.name, "expired", TEST_HOSTNAME, expired=True)
            cls.expired_available = True
        except Exception:
            cls.expired_available = False

        def tls_server(cert, key, host=CONNECT_IP):
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert), str(key))
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            return _RecordingServer(ctx, host=host).start()

        cls.tls_good = tls_server(cls.good_cert, cls.good_key)
        cls.tls_wrong = tls_server(cls.wrong_cert, cls.wrong_key)
        cls.tls_expired = (tls_server(cls.expired_cert, cls.expired_key)
                           if cls.expired_available else None)
        cls.plain = _RecordingServer().start()
        cls.plain_slow = _RecordingServer().start()
        cls.ipv6_available = False
        cls.plain6 = cls.tls6 = cls.tls6_ip = None
        try:
            cls.plain6 = _RecordingServer(host="::1").start()
            cls.tls6 = tls_server(cls.good_cert, cls.good_key, host="::1")
            cls.good_ip6_cert, cls.good_ip6_key, cls.good_ip6_der = _mint(
                cls.openssl, cls.temp.name, "good6", "::1", san="IP:::1")
            cls.tls6_ip = tls_server(cls.good_ip6_cert, cls.good_ip6_key,
                                    host="::1")
            cls.ipv6_available = True
        except OSError:
            # No IPv6 loopback on this machine: IPv6 cases are skipped.
            for server in (cls.plain6, cls.tls6, cls.tls6_ip):
                if server is not None:
                    server.stop()
            cls.plain6 = cls.tls6 = cls.tls6_ip = None
        cls.results = {}
        try:
            cls._run_all()
        except BaseException:
            cls._shutdown()
            cls.temp.cleanup()
            raise
        for name, result in cls.results.items():
            sys.stderr.write(
                "[pinned-probe] "
                f"{name}: outcome={result['fields'].get('outcome')} "
                f"stage={result['fields'].get('failed_stage')} "
                f"cert={result['fields'].get('cert_class')} "
                f"bits={result['fields'].get('cert_status_bits')} "
                f"sc={result['fields'].get('sc_error')} "
                f"status={result['fields'].get('http_status')} "
                f"marker={result['fields'].get('body_marker')} "
                f"alpn={result['fields'].get('alpn_offered')}/"
                f"{result['fields'].get('alpn_negotiated')} "
                f"sni={[e['sni'] for e in result['entries']]} "
                f"host={[e['host_header'] for e in result['entries']]}\n")

    @classmethod
    def _run(cls, name, server, scheme, server_name, path="/probe",
              connect_ip=CONNECT_IP, authority_port=True, authority=None,
              timeout_ms=5000, max_body=1 << 20, alpn=0, extra_der=None,
              use_proxy=0, cancel_after_ms=0, headers="-", stream_mode="none"):
        before = len(server)
        if authority is None:
            authority = (f"{TEST_HOSTNAME}:{server.port}" if authority_port
                         else CONNECT_IP)
        run = subprocess.run(
            [str(cls.exe), scheme, connect_ip, server_name or "-",
             authority, str(server.port), path, str(timeout_ms),
             str(max_body), str(alpn),
             str(extra_der) if extra_der else "-",
              str(use_proxy), str(cancel_after_ms), headers, stream_mode],
            capture_output=True, text=True, timeout=60, cwd=cls.temp.name)
        if run.stderr:
            sys.stderr.write(f"[harness:{name}] {run.stderr}")
        if run.returncode != 0:
            raise AssertionError(
                f"{name}: harness exited {run.returncode}: {run.stderr} {run.stdout}")
        deadline = time.time() + 4
        while len(server) == before and time.time() < deadline:
            time.sleep(0.05)
        time.sleep(0.15)  # let the handler finish recording SNI/Host
        cls.results[name] = {"fields": _parse_kv(run.stdout),
                             "entries": server.since(before)}

    @classmethod
    def _run_all(cls):
        good = cls.tls_good
        cls._run("http_probe", cls.plain, "http", None)
        cls._run("http_chunked", cls.plain, "http", None, path="/chunked")
        cls._run("http_close", cls.plain, "http", None, path="/close")
        cls._run("http_bigcap", cls.plain, "http", None, max_body=8)
        cls._run("http_stream_large", cls.plain, "http", None,
                 path="/large", max_body=3 << 20, stream_mode="stream")
        cls._run("http_stream_chunked", cls.plain, "http", None,
                 path="/chunked", stream_mode="stream")
        cls._run("http_stream_close", cls.plain, "http", None,
                 path="/close", stream_mode="stream")
        cls._run("http_stream_cap", cls.plain, "http", None,
                 path="/large", max_body=1 << 20, stream_mode="stream")
        cls._run("http_stream_reject_headers", cls.plain, "http", None,
                 stream_mode="reject_headers")
        cls._run("http_stream_reject_body", cls.plain, "http", None,
                 stream_mode="reject_body")
        cls._run("https_trusted", good, "https", TEST_HOSTNAME,
                 extra_der=cls.good_der)
        cls._run("https_stream_large", good, "https", TEST_HOSTNAME,
                 path="/large", max_body=3 << 20, stream_mode="stream",
                 extra_der=cls.good_der)
        cls._run("https_stream_wrong_name", cls.tls_wrong, "https",
                 TEST_HOSTNAME, extra_der=cls.wrong_der, stream_mode="stream")
        cls._run("https_trusted_chunked", good, "https", TEST_HOSTNAME,
                 path="/chunked", extra_der=cls.good_der)
        cls._run("https_untrusted", good, "https", TEST_HOSTNAME)
        cls._run("https_wrongname_trusted", cls.tls_wrong, "https",
                 TEST_HOSTNAME, extra_der=cls.wrong_der)
        cls._run("https_wrongname_untrusted", cls.tls_wrong, "https",
                 TEST_HOSTNAME)
        if cls.expired_available:
            cls._run("https_expired_trusted", cls.tls_expired, "https",
                     TEST_HOSTNAME, extra_der=cls.expired_der)
        cls._run("https_empty_server_name", good, "https", None,
                 extra_der=cls.good_der)
        cls._run("http_hostname_ip", cls.plain, "http", None,
                 connect_ip="localhost")
        cls._run("https_use_proxy", good, "https", TEST_HOSTNAME,
                 extra_der=cls.good_der, use_proxy=1)
        cls._run("cancel_preset", cls.plain, "http", None, cancel_after_ms=-1)
        cls._run("https_alpn", good, "https", TEST_HOSTNAME, alpn=1,
                 extra_der=cls.good_der)
        cls._run("cancel_mid_recv", cls.plain_slow, "http", None,
                 path="/slow", cancel_after_ms=300)
        cls._run("recv_timeout", cls.plain_slow, "http", None,
                 path="/slow", timeout_ms=700)
        if cls.ipv6_available:
            cls._run("http_ipv6_probe", cls.plain6, "http", None,
                     connect_ip="::1", authority=f"[::1]:{cls.plain6.port}")
            cls._run("https_ipv6_dns_name", cls.tls6, "https", TEST_HOSTNAME,
                     connect_ip="::1", extra_der=cls.good_der)
            cls._run("https_ipv6_literal", cls.tls6_ip, "https", "::1",
                     connect_ip="::1",
                     authority=f"[::1]:{cls.tls6_ip.port}",
                     extra_der=cls.good_ip6_der)
            cls._run("https_ipv6_wrong_name", cls.tls6, "https", "other.test",
                     connect_ip="::1", extra_der=cls.good_der)

    @classmethod
    def _shutdown(cls):
        for server in (getattr(cls, "tls_good", None),
                       getattr(cls, "tls_wrong", None),
                       getattr(cls, "tls_expired", None),
                       getattr(cls, "plain", None),
                       getattr(cls, "plain_slow", None),
                       getattr(cls, "plain6", None),
                       getattr(cls, "tls6", None),
                       getattr(cls, "tls6_ip", None)):
            if server is not None:
                server.stop()

    @classmethod
    def tearDownClass(cls):
        cls._shutdown()
        cls.temp.cleanup()

    # ---------- static guarantees ----------

    def test_header_never_ignores_cert_errors_or_touches_stores(self):
        header = (ROOT / "native" / "pinned_probe.h").read_text(encoding="utf-8")
        self.assertNotIn("SECURITY_FLAG_IGNORE", header)
        self.assertNotIn("SCH_CRED_NO_SERVERNAME_CHECK", header)
        self.assertNotIn("CertOpenSystemStore", header)
        self.assertNotIn("CERT_SYSTEM_STORE", header)
        self.assertIn("SCH_CRED_MANUAL_CRED_VALIDATION", header)
        self.assertIn("CERT_CHAIN_POLICY_SSL", header)
        self.assertIn("inet_pton", header)
        self.assertNotIn("getaddrinfo", header)
        # Harness trust comes only from a MEMORY store (test-local).
        self.assertIn("CERT_STORE_PROV_MEMORY", HARNESS_CPP)
        self.assertNotIn("CertOpenSystemStore", HARNESS_CPP)

    def test_cert_classification_unit(self):
        run = subprocess.run([str(self.exe), "unit"], capture_output=True,
                             text=True, timeout=30, cwd=self.temp.name)
        self.assertEqual(run.returncode, 0, run.stderr)
        fields = _parse_kv(run.stdout)
        self.assertEqual(fields["cls_wrong"], "wrong_name")
        self.assertEqual(fields["cls_expired"], "expired")
        self.assertEqual(fields["cls_untrusted"], "untrusted")
        self.assertEqual(fields["cls_cn"], "wrong_name")
        self.assertEqual(fields["cls_root"], "untrusted")
        self.assertEqual(fields["cls_chain_expired"], "expired")
        self.assertEqual(fields["cls_trust_root"], "untrusted")
        self.assertEqual(fields["outcome_wrong_name"], "cert_wrong_name")

    def test_spike_doc_records_prototype_outcome(self):
        doc = (ROOT / "native" / "CAPTURE_PINNING_SPIKE.md").read_text(
            encoding="utf-8")
        self.assertIn("pinned_probe.h", doc)
        self.assertIn("Option 3 prototype outcome", doc)

    # ---------- plaintext (Option-2 path) ----------

    def _assert_http_ok(self, name, server):
        result = self.results[name]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["outcome"], "ok", fields)
        self.assertEqual(fields["http_status"], "200")
        self.assertEqual(fields["body_marker"], "1")
        body = base64.b64decode(fields["body_b64"])
        self.assertEqual(body, MARKER + b"\n")
        self.assertTrue(entries)
        self.assertEqual(entries[0]["peer_ip"], CONNECT_IP)
        self.assertEqual(entries[0]["host_header"],
                         f"{TEST_HOSTNAME}:{server.port}")
        self.assertTrue(entries[0]["request_received"])

    def test_http_probe(self):
        self._assert_http_ok("http_probe", self.plain)

    def test_http_chunked(self):
        self._assert_http_ok("http_chunked", self.plain)
        fields = self.results["http_chunked"]["fields"]
        self.assertEqual(fields.get("header.transfer-encoding"), "chunked")

    def test_http_close_delimited(self):
        self._assert_http_ok("http_close", self.plain)

    def test_http_body_cap_fail_closed(self):
        result = self.results["http_bigcap"]
        fields = result["fields"]
        self.assertEqual(fields["outcome"], "response_too_large")
        self.assertEqual(fields["truncated"], "1")
        self.assertEqual(fields["http_status"], "200")

    def test_pinned_streaming_keeps_bodies_out_of_result(self):
        for name, count in (("http_stream_large", 2 * 1024 * 1024 + 7),
                            ("http_stream_chunked", len(MARKER) + 1),
                            ("http_stream_close", len(MARKER) + 1),
                            ("https_stream_large", 2 * 1024 * 1024 + 7)):
            with self.subTest(name=name):
                fields = self.results[name]["fields"]
                self.assertEqual(fields["outcome"], "ok", fields)
                self.assertEqual(int(fields["streamed_bytes"]), count)
                self.assertGreater(int(fields["streamed_chunks"]), 0)
                self.assertEqual(fields["body_len"], "0")
                self.assertEqual(fields["response_complete"], "1")
        https = self.results["https_stream_large"]["entries"][0]
        self.assertEqual(https["sni"], TEST_HOSTNAME)
        self.assertEqual(https["host_header"], f"{TEST_HOSTNAME}:{self.tls_good.port}")
        cap = self.results["http_stream_cap"]["fields"]
        self.assertEqual(cap["outcome"], "response_too_large")
        self.assertEqual(cap["streamed_bytes"], "0")
        refused = self.results["https_stream_wrong_name"]
        self.assertEqual(refused["fields"]["outcome"], "cert_wrong_name")
        self.assertEqual(refused["fields"]["streamed_bytes"], "0")
        self.assertFalse(refused["entries"][0]["request_received"])

    def test_stream_rejection_never_writes_unapproved_body(self):
        headers = self.results["http_stream_reject_headers"]["fields"]
        self.assertEqual(headers["outcome"], "callback_failed")
        self.assertEqual(headers["failed_stage"], "headers")
        self.assertEqual(headers["streamed_bytes"], "0")
        body = self.results["http_stream_reject_body"]["fields"]
        self.assertEqual(body["outcome"], "callback_failed")
        self.assertEqual(body["failed_stage"], "sink")
        self.assertEqual(body["body_len"], "0")

    # ---------- https (Schannel path) ----------

    def _assert_https_ok(self, name, server):
        result = self.results[name]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["outcome"], "ok", fields)
        self.assertEqual(fields["http_status"], "200")
        self.assertEqual(fields["body_marker"], "1")
        # The load-bearing evidence: dialed 127.0.0.1, yet the server
        # saw SNI and Host for the caller-chosen name.
        self.assertTrue(entries)
        self.assertEqual(entries[0]["peer_ip"], CONNECT_IP)
        self.assertEqual(entries[0]["sni"], TEST_HOSTNAME)
        self.assertEqual(entries[0]["host_header"],
                         f"{TEST_HOSTNAME}:{server.port}")

    def test_https_trusted_via_memory_store(self):
        self._assert_https_ok("https_trusted", self.tls_good)

    def test_https_trusted_chunked(self):
        self._assert_https_ok("https_trusted_chunked", self.tls_good)

    def test_https_untrusted_fail_closed_with_sni(self):
        result = self.results["https_untrusted"]
        fields, entries = result["fields"], result["entries"]
        self.assertIn(fields["outcome"], CERT_OUTCOMES, fields)
        self.assertEqual(fields["cert_class"], "untrusted")
        self.assertEqual(fields["http_status"], "0")
        # Handshake reached cert validation: server saw our SNI, but no
        # HTTP request was ever sent over the rejected certificate.
        self.assertTrue(entries)
        self.assertEqual(entries[0]["sni"], TEST_HOSTNAME)
        self.assertFalse(entries[0]["request_received"])

    def test_https_wrong_name_trusted_root_fail_closed(self):
        result = self.results["https_wrongname_trusted"]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["outcome"], "cert_wrong_name", fields)
        self.assertEqual(fields["cert_class"], "wrong_name")
        self.assertTrue(entries)
        self.assertEqual(entries[0]["sni"], TEST_HOSTNAME)
        self.assertFalse(entries[0]["request_received"])

    def test_https_wrong_name_untrusted_fail_closed(self):
        result = self.results["https_wrongname_untrusted"]
        fields, entries = result["fields"], result["entries"]
        self.assertIn(fields["outcome"], CERT_OUTCOMES, fields)
        self.assertTrue(entries)
        self.assertEqual(entries[0]["sni"], TEST_HOSTNAME)
        self.assertFalse(entries[0]["request_received"])

    def test_https_expired_fail_closed(self):
        if not self.expired_available:
            self.skipTest("openssl here cannot mint a backdated cert")
        result = self.results["https_expired_trusted"]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["outcome"], "cert_expired", fields)
        self.assertEqual(fields["cert_class"], "expired")
        self.assertTrue(entries)
        self.assertEqual(entries[0]["sni"], TEST_HOSTNAME)
        self.assertFalse(entries[0]["request_received"])

    def test_https_alpn_opt_in_is_honest(self):
        result = self.results["https_alpn"]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["alpn_offered"], "http/1.1")
        if fields["outcome"] == "ok":
            # SCH_CREDENTIALS accepted on this build; request completed.
            self.assertEqual(fields["alpn_negotiated"], "http/1.1")
            self._assert_https_ok("https_alpn", self.tls_good)
        else:
            # Fail-closed: credential with ALPN unavailable here; the
            # probe did not silently retry without ALPN or connect.
            # Newer Schannel builds get past credential acquisition but the
            # fixture closes during the handshake (recv_failed); both are
            # honest fail-closed outcomes with no HTTP request.
            self.assertIn(fields["outcome"],
                          ("tls_handshake_failed", "recv_failed"), fields)
            if fields["outcome"] == "tls_handshake_failed":
                self.assertEqual(fields["failed_stage"],
                                 "acquire_credentials")
                self.assertEqual(entries, [])
            else:
                # Newer Schannel completed the handshake and sent the
                # request before the read failed; that is still not a
                # silent retry without ALPN.
                self.assertTrue(entries, fields)
                self.assertTrue(entries[0]["request_received"], entries[0])

    # ---------- refusals / cancellation / timeouts ----------

    def test_https_empty_server_name_refused(self):
        result = self.results["https_empty_server_name"]
        self.assertEqual(result["fields"]["outcome"], "invalid_argument")
        self.assertEqual(result["entries"], [])

    def test_hostname_connect_target_refused_no_dns(self):
        result = self.results["http_hostname_ip"]
        self.assertEqual(result["fields"]["outcome"], "invalid_argument")
        self.assertEqual(result["entries"], [])

    def test_use_proxy_refused(self):
        result = self.results["https_use_proxy"]
        self.assertEqual(result["fields"]["outcome"], "refused_proxy")
        self.assertEqual(result["entries"], [])

    def test_cancel_preset(self):
        result = self.results["cancel_preset"]
        self.assertEqual(result["fields"]["outcome"], "cancelled")
        self.assertEqual(result["entries"], [])

    def test_cancel_mid_recv(self):
        result = self.results["cancel_mid_recv"]
        self.assertIn(result["fields"]["outcome"], ("cancelled", "timeout"), result["fields"])
        self.assertEqual(result["fields"]["outcome"], "cancelled")

    def test_recv_timeout(self):
        result = self.results["recv_timeout"]
        self.assertEqual(result["fields"]["outcome"], "timeout")

    # ---------- IPv6 loopback (::1) ----------

    def test_ipv6_http_probe_uses_sockaddr_in6_and_preserves_host(self):
        if not self.ipv6_available:
            self.skipTest("IPv6 loopback unavailable")
        fields = self.results["http_ipv6_probe"]["fields"]
        entries = self.results["http_ipv6_probe"]["entries"]
        self.assertEqual(fields["outcome"], "ok", fields)
        self.assertEqual(fields["body_marker"], "1")
        self.assertTrue(entries)
        self.assertEqual(entries[0]["peer_ip"], "::1")
        self.assertEqual(entries[0]["host_header"], f"[::1]:{self.plain6.port}")

    def test_ipv6_https_keeps_dns_sni_and_host_while_dialing_loopback(self):
        if not self.ipv6_available:
            self.skipTest("IPv6 loopback unavailable")
        fields = self.results["https_ipv6_dns_name"]["fields"]
        entries = self.results["https_ipv6_dns_name"]["entries"]
        self.assertEqual(fields["outcome"], "ok", fields)
        self.assertTrue(entries)
        self.assertEqual(entries[0]["peer_ip"], "::1")
        self.assertEqual(entries[0]["sni"], TEST_HOSTNAME)
        self.assertEqual(entries[0]["host_header"],
                         f"{TEST_HOSTNAME}:{self.tls6.port}")

    def test_ipv6_https_ip_literal_certificate(self):
        if not self.ipv6_available:
            self.skipTest("IPv6 loopback unavailable")
        fields = self.results["https_ipv6_literal"]["fields"]
        entries = self.results["https_ipv6_literal"]["entries"]
        self.assertEqual(fields["outcome"], "ok", fields)
        self.assertTrue(entries)
        self.assertEqual(entries[0]["peer_ip"], "::1")
        # RFC 6066 forbids an IP-literal SNI, so Schannel may send none;
        # the target name still drives certificate validation (IP SAN).
        self.assertIn(entries[0]["sni"], (None, "::1"))
        self.assertEqual(entries[0]["host_header"], f"[::1]:{self.tls6_ip.port}")

    def test_ipv6_https_wrong_name_fails_closed(self):
        if not self.ipv6_available:
            self.skipTest("IPv6 loopback unavailable")
        fields = self.results["https_ipv6_wrong_name"]["fields"]
        entries = self.results["https_ipv6_wrong_name"]["entries"]
        self.assertEqual(fields["outcome"], "cert_wrong_name", fields)
        self.assertTrue(entries)
        self.assertFalse(entries[0]["request_received"])


if __name__ == "__main__":
    unittest.main()
