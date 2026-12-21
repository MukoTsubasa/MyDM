"""A1 WINHTTP_OPTION_RESOLUTION_HOSTNAME pinning experiment (empirical).

Compiles native/pinning_experiment.cpp with zig c++, mints a *local*
self-signed cert for the unresolvable name ``pinning.test`` (openssl CLI
if present, else the ``cryptography`` package, else plaintext HTTP only;
never touches any system trust store), and runs the WinHTTP client
against 127.0.0.1 servers that record peer address, TLS SNI (via the
Python ``ssl`` sni_callback) and the HTTP Host header.

Modes (see native/pinning_experiment.cpp and the "A1 experiment outcome"
section of native/CAPTURE_PINNING_SPIKE.md for the recorded result):

  a2_*  WinHttpConnect(validated IP) + resolution hostname = test name
        (the wiring this experiment was asked to check first)
  a1_*  WinHttpConnect(test name)  + resolution hostname = validated IP
        (the spike's Option-4 A1 wiring)
  b_*   control: connect by the (unresolvable) test name, no option
  c_*   connect by IP, no option (expect TLS name failure)
  *_localhost control: connect by ``localhost``, no option

Because the fixture cert is self-signed and is *not* installed anywhere,
every TLS mode must fail certificate verification at the client; what
distinguishes the modes is (i) whether a TCP/TLS connection reaches the
127.0.0.1 server at all, (ii) the SNI the server sees, and (iii) the
WinHTTP error class (CN-invalid vs invalid-CA). Host-header behaviour is
only observable over plaintext HTTP (a rejected TLS handshake never
reaches HTTP), which is why the *_http_* modes exist.

The experiment program must never contain SECURITY_FLAG_IGNORE_*; a
test below enforces that so the experiment cannot be silently weakened.
"""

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
MARKER = b"PINNING_EXPERIMENT_OK"
CERT_ERROR_CODES = {12037, 12038, 12045, 12057, 12175, 12190}


def _find_openssl():
    """Return an openssl executable path or None (never installs anything)."""
    found = shutil.which("openssl")
    if found:
        return found
    # Git for Windows ships openssl off-PATH; using it read-only to mint a
    # throwaway local cert is safe and touches no trust store.
    candidate = pathlib.Path(r"C:\Program Files\Git\usr\bin\openssl.exe")
    if candidate.is_file():
        return str(candidate)
    return None


def _mint_cert_openssl(openssl, tmp):
    cert = pathlib.Path(tmp) / "pinning.test.crt.pem"
    key = pathlib.Path(tmp) / "pinning.test.key.pem"
    run = subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048",
         "-keyout", str(key), "-out", str(cert), "-days", "2", "-nodes",
         "-subj", f"/CN={TEST_HOSTNAME}",
         "-addext", f"subjectAltName=DNS:{TEST_HOSTNAME}"],
        capture_output=True, text=True, timeout=60)
    if run.returncode != 0:
        raise RuntimeError(f"openssl cert mint failed: {run.stderr}")
    # Record what the fixture cert actually says (presented to clients).
    info = subprocess.run(
        [openssl, "x509", "-in", str(cert), "-noout",
         "-subject", "-ext", "subjectAltName"],
        capture_output=True, text=True, timeout=30)
    return cert, key, (info.stdout + info.stderr).strip()


def _mint_cert_cryptography(tmp):
    """Fallback when no openssl CLI exists: `cryptography` package only."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, TEST_HOSTNAME)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName(TEST_HOSTNAME)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path = pathlib.Path(tmp) / "pinning.test.crt.pem"
    key_path = pathlib.Path(tmp) / "pinning.test.key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    info = f"subject=CN={TEST_HOSTNAME} SAN=DNS:{TEST_HOSTNAME}"
    return cert_path, key_path, info


class _RecordingServer:
    """Sequential 127.0.0.1 HTTP(S) server recording peer/SNI/Host.

    Sequential handling is enough: the experiment runs one client mode at
    a time. Each accepted connection appends one entry dict to
    ``entries`` *before* the TLS handshake, so an SNI arriving in a
    ClientHello is recorded even when the client then rejects our
    (self-signed) certificate and aborts the handshake.
    """

    def __init__(self, ssl_context=None):
        self.entries = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((CONNECT_IP, 0))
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
            conn.settimeout(5)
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
                body = MARKER + b"\n"
                response = (b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: text/plain\r\n"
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


class NativePinningExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-pinning-experiment-",
            dir=isolated if isolated.is_dir() else None)
        tmp = pathlib.Path(cls.temp.name)
        cls.exe = tmp / "pinning_experiment.exe"
        compiled = subprocess.run(
            [zig, "c++", "-std=c++17", "-O0", "-Wall", "-Wextra",
             str(ROOT / "native" / "pinning_experiment.cpp"),
             "-o", str(cls.exe), "-lwinhttp", "-lws2_32"],
            capture_output=True, text=True, timeout=180, cwd=cls.temp.name)
        if compiled.returncode:
            cls.temp.cleanup()
            raise AssertionError(compiled.stderr)

        # --- local fixture cert: openssl CLI, else cryptography, else none.
        cls.openssl = _find_openssl()
        cls.openssl_version = "(openssl CLI not found)"
        cls.cert_method = "none"
        cls.cert_info = ""
        cls.cert_path = cls.key_path = None
        if cls.openssl:
            ver = subprocess.run([cls.openssl, "version"],
                                 capture_output=True, text=True, timeout=15)
            cls.openssl_version = ver.stdout.strip()
            try:
                cls.cert_path, cls.key_path, cls.cert_info = \
                    _mint_cert_openssl(cls.openssl, cls.temp.name)
                cls.cert_method = "openssl-cli"
            except Exception as exc:  # fall through to cryptography
                cls.cert_info = f"openssl mint failed: {exc}"
        if cls.cert_path is None:
            try:
                cls.cert_path, cls.key_path, cls.cert_info = \
                    _mint_cert_cryptography(cls.temp.name)
                cls.cert_method = "cryptography"
            except ImportError:
                cls.cert_method = "none (no openssl CLI, no cryptography)"
        cls.tls_available = cls.cert_path is not None

        # --- servers (ephemeral loopback ports only).
        cls.tls_server = None
        if cls.tls_available:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cls.cert_path), str(cls.key_path))
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            cls.tls_server = _RecordingServer(ctx).start()
        cls.plain_server = _RecordingServer().start()

        # --- run every mode once; individual tests assert on the record.
        cls.results = {}
        try:
            for name, connect_host, server, resolution, host_header \
                    in cls._mode_table():
                cls.results[name] = cls._run_mode(
                    name, connect_host, server.port, resolution, host_header)
        except BaseException:
            cls._shutdown_servers()
            cls.temp.cleanup()
            raise
        for name, result in cls.results.items():
            res_ok = [k for k, v in result["fields"].items()
                      if k.startswith("set_resolution_")
                      and k.endswith("_ok") and v == "1"]
            sys.stderr.write(
                "[pinning-experiment] "
                f"{name}: outcome={result['fields'].get('outcome')} "
                f"error={result['fields'].get('error_code')}/"
                f"{result['fields'].get('error_name')} "
                f"cert_class={result['fields'].get('cert_class')} "
                f"status={result['fields'].get('status')} "
                f"marker={result['fields'].get('body_marker')} "
                f"conninfo={result['fields'].get('connection_info_remote')} "
                f"res_applied={result['fields'].get('resolution_hostname_applied')} "
                f"res_ok={res_ok} "
                f"sni={[e['sni'] for e in result['entries']]} "
                f"host={[e['host_header'] for e in result['entries']]} "
                f"peers={[e['peer_ip'] for e in result['entries']]}\n")

    @classmethod
    def _mode_table(cls):
        tls_port = cls.tls_server.port if cls.tls_server else None
        plain_port = cls.plain_server.port
        host_tls = f"{TEST_HOSTNAME}:{tls_port}" if tls_port else None
        host_plain = f"{TEST_HOSTNAME}:{plain_port}"
        table = []
        if cls.tls_server is not None:
            table += [
                ("a2_tls", CONNECT_IP, cls.tls_server, TEST_HOSTNAME, host_tls),
                ("a1_tls", TEST_HOSTNAME, cls.tls_server, CONNECT_IP, host_tls),
                ("b_tls", TEST_HOSTNAME, cls.tls_server, None, None),
                ("c_tls", CONNECT_IP, cls.tls_server, None, None),
                ("localhost_tls", "localhost", cls.tls_server, None, None),
            ]
        table += [
            ("a2_http", CONNECT_IP, cls.plain_server, TEST_HOSTNAME, host_plain),
            ("a1_http", TEST_HOSTNAME, cls.plain_server, CONNECT_IP, host_plain),
            ("b_http", TEST_HOSTNAME, cls.plain_server, None, None),
            ("c_http", CONNECT_IP, cls.plain_server, None, None),
            # Option-2 wiring (spike): IP connect + explicit Host header,
            # no resolution option. Tests whether WinHTTP honours a
            # caller Host over the synthesized IP one (plain http only).
            ("ip_explicit_host_http", CONNECT_IP, cls.plain_server,
             None, host_plain),
        ]
        return table

    @classmethod
    def _run_mode(cls, name, connect_host, port, resolution, host_header):
        server = cls.tls_server if name.endswith("_tls") or \
            name == "localhost_tls" else cls.plain_server
        before = len(server)
        secure = "1" if server is cls.tls_server else "0"
        run = subprocess.run(
            [str(cls.exe), name, connect_host, str(port), "/probe",
             resolution or "-", host_header or "-", secure],
            capture_output=True, text=True, timeout=30, cwd=cls.temp.name)
        if run.returncode != 0:
            raise AssertionError(
                f"{name}: experiment program exited {run.returncode}: "
                f"{run.stderr} {run.stdout}")
        # The (sequential) server may still be finishing a failed
        # handshake when the client exits; give it a moment if the
        # client got far enough that a connection should exist.
        deadline = time.time() + 3
        while len(server) == before and time.time() < deadline:
            time.sleep(0.05)
        return {"fields": _parse_kv(run.stdout), "raw": run.stdout,
                "entries": server.since(before)}

    @classmethod
    def _shutdown_servers(cls):
        for server in (getattr(cls, "tls_server", None),
                       getattr(cls, "plain_server", None)):
            if server is not None:
                server.stop()

    @classmethod
    def tearDownClass(cls):
        cls._shutdown_servers()
        cls.temp.cleanup()

    # ---------- environment / fixture facts ----------

    def test_experiment_program_never_ignores_cert_errors(self):
        source = (ROOT / "native" / "pinning_experiment.cpp").read_text(
            encoding="utf-8")
        self.assertIn("WINHTTP_OPTION_RESOLUTION_HOSTNAME", source)
        self.assertIn("WINHTTP_FLAG_SECURE", source)
        self.assertIn("WINHTTP_ACCESS_TYPE_NO_PROXY", source)
        self.assertNotIn("SECURITY_FLAG_IGNORE", source)

    def test_test_hostname_is_unresolvable_poisoned_dns(self):
        # The whole point: pinning.test must NOT resolve here, so any
        # connection that reaches the server was dialed from the IP
        # argument / resolution-hostname IP literal, not from DNS.
        try:
            socket.getaddrinfo(TEST_HOSTNAME, 443, type=socket.SOCK_STREAM)
        except socket.gaierror:
            return
        self.skipTest("pinning.test unexpectedly resolves in this "
                      "environment; poisoned-DNS premise unavailable")

    def test_local_cert_fixture(self):
        if not self.tls_available:
            self.skipTest(f"no TLS fixture available "
                          f"(method={self.cert_method}); "
                          "plaintext modes still ran")
        self.assertIn(self.cert_method, ("openssl-cli", "cryptography"))
        squashed = self.cert_info.replace(" ", "")
        self.assertIn("CN=pinning.test", squashed)
        self.assertIn("DNS:pinning.test", squashed)
        # The cert must NOT carry an IP SAN, otherwise the c_* mode
        # (IP connect, no option) could not be told apart by name.
        self.assertNotIn("127.0.0.1", self.cert_info)

    # ---------- TLS modes ----------

    def _tls_result(self, name):
        if not self.tls_available:
            self.skipTest(f"TLS not testable here (method="
                          f"{self.cert_method})")
        return self.results[name]

    def _assert_resolution_option_rejected(self, result):
        # Recorded on Windows 10 22H2 (build 19045): every
        # WINHTTP_OPTION_RESOLUTION_HOSTNAME try (request/connect/
        # session handle x wide byte/char/null, ANSI and pointer-pointer
        # buffers; values pinning.test / 127.0.0.1 / localhost /
        # example.com) failed with ERROR_WINHTTP_INVALID_OPTION (12009),
        # while WINHTTP_OPTION_DISABLE_FEATURE on the same request
        # handle succeeded -- so SetOption itself works and this option
        # is simply not accepted by this WinHTTP build. The program
        # refuses to send after a failed set, so no connection happens.
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["disable_redirects_ok"], "1")
        if fields["resolution_hostname_applied"] != "0":
            # Newer WinHTTP builds accept this option. The recorded premise
            # (Windows 10 22H2 rejects it with 12009) is then unavailable, but
            # the experiment still must never send a request after a failed
            # option set.
            self.skipTest("this WinHTTP build accepts RESOLUTION_HOSTNAME; "
                          "the Windows 10 rejection premise does not hold")
        self.assertEqual(fields["resolution_hostname_applied"], "0")
        self.assertEqual(fields["error_code"], "12009")
        self.assertEqual(fields["error_name"], "INVALID_OPTION")
        self.assertEqual(fields["failed_stage"], "set_resolution_hostname")
        self.assertEqual(entries, [])

    def test_a2_ip_connect_resolution_name_tls(self):
        # Asked wiring: WinHttpConnect(127.0.0.1) + resolution hostname
        # = pinning.test. Outcome (first empirical run, see spike doc):
        # the option cannot even be set on this build.
        self._assert_resolution_option_rejected(self._tls_result("a2_tls"))

    def test_a1_hostname_connect_resolution_ip_tls(self):
        # Spike Option-4 A1: WinHttpConnect(pinning.test) + resolution
        # hostname = 127.0.0.1. Same rejection (see helper above).
        self._assert_resolution_option_rejected(self._tls_result("a1_tls"))

    def test_b_control_hostname_connect_tls(self):
        result = self._tls_result("b_tls")
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["error_code"], "12007")  # NAME_NOT_RESOLVED
        self.assertEqual(fields["error_name"], "NAME_NOT_RESOLVED")
        self.assertEqual(entries, [])

    def test_c_ip_connect_no_option_tls(self):
        result = self._tls_result("c_tls")
        fields, entries = result["fields"], result["entries"]
        self.assertTrue(entries, "server saw no connection for c_tls")
        self.assertTrue(all(e["peer_ip"] == CONNECT_IP for e in entries))
        self.assertEqual(fields["outcome"], "failed")
        # Observed: WinHTTP collapses name-mismatch + untrusted-CA into
        # ERROR_WINHTTP_SECURE_FAILURE (12175) on this build, and sends
        # no SNI at all for an IP-literal connect.
        self.assertEqual(fields["error_code"], "12175")
        self.assertEqual(fields["cert_class"], "secure_failure")
        self.assertTrue(all(e["sni"] is None for e in entries))

    def test_localhost_control_tls(self):
        result = self._tls_result("localhost_tls")
        fields, entries = result["fields"], result["entries"]
        self.assertTrue(entries, "server saw no connection for localhost")
        self.assertEqual(fields["outcome"], "failed")
        self.assertEqual(fields["error_code"], "12175")
        # Hostname connect (no option) does send SNI, derived from the
        # WinHttpConnect name -- the behaviour pinning would need to
        # preserve while dialing a validated IP instead.
        self.assertEqual([e["sni"] for e in entries], ["localhost"])

    # ---------- plaintext modes (Host header observable) ----------

    def test_a2_http_host_header_and_dialed_ip(self):
        # Same rejection as TLS (setting happens before send, scheme
        # independent): no dial, no Host header ever reaches a server.
        self._assert_resolution_option_rejected(self.results["a2_http"])

    def test_a1_http_host_header_and_dialed_ip(self):
        self._assert_resolution_option_rejected(self.results["a1_http"])

    def test_b_control_hostname_connect_http(self):
        result = self.results["b_http"]
        self.assertEqual(result["fields"]["error_code"], "12007")
        self.assertEqual(result["entries"], [])

    def test_c_ip_connect_no_option_http(self):
        result = self.results["c_http"]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["status"], "200")
        self.assertEqual(fields["body_marker"], "1")
        self.assertTrue(entries)
        self.assertEqual(entries[0]["host_header"],
                         f"{CONNECT_IP}:{self.plain_server.port}")

    def test_ip_connect_explicit_host_header_http(self):
        result = self.results["ip_explicit_host_http"]
        fields, entries = result["fields"], result["entries"]
        self.assertEqual(fields["status"], "200")
        self.assertEqual(fields["body_marker"], "1")
        self.assertTrue(entries)
        self.assertEqual(entries[0]["host_header"],
                         f"{TEST_HOSTNAME}:{self.plain_server.port}")

    def test_spike_doc_records_a1_outcome(self):
        doc = (ROOT / "native" / "CAPTURE_PINNING_SPIKE.md").read_text(
            encoding="utf-8")
        for token in ("A1 experiment outcome",
                      "WINHTTP_OPTION_RESOLUTION_HOSTNAME",
                      "pinning_experiment.cpp"):
            self.assertIn(token, doc)


if __name__ == "__main__":
    unittest.main()
