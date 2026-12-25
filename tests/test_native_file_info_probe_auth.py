"""S10a: File Info size probe authentication and refresh-candidate isolation.

The File Info dialog probes the size in a worker (app/main.py:464-499).  In
Python the probe sends the captured Referer and the dedicated ``cookies``
field; the transfer itself adds the matching site-login Basic value
(core/downloader.py:303-321).  The native probe must use the same request
identity, but only while every hop stays same-origin with the job URL: a
redirect to another origin (or an https->http downgrade) must never receive
the job's Referer/Cookie/Authorization.  ``Range: bytes=0-0`` is the probe's
own header; captured Range/If-Range/Host/framing headers are dropped.

Proxy behaviour: the probe follows the same route as a transfer through
download_pinned_hop.  A configured plain HTTP proxy is used for a trusted
(user-origin) job and the proxy resolves the origin (no client DNS pinning is
claimed on that hop); an unsupported route refuses instead of silently
falling back to a direct anonymous request.  Browser-captured rows keep the
existing policy: a named proxy route requires trusted manual provenance.

Source invariants pin the wiring in native/main.cpp.  Runtime checks drive
the ``--file-info-probe`` test hook of an isolated native build supplied
through ``MYDM_NATIVE_TEST_EXE`` (never ``native/out``) against loopback
servers.  Build the executable into a private sentinel directory with
TEMP/TMP and the Zig cache variables pointing inside it, then run:

    set MYDM_NATIVE_TEST_EXE=D:\\mydm-s10a-probe-<GUID>\\MyDMNative.exe
    python -m unittest tests.test_native_file_info_probe_auth -v
"""

import base64
import ctypes
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))

COOKIE = "session-cookie-secret"
USER = "alice"
PASSWORD = "pa55word"
BASIC = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode("ascii")


def slice_between(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


class FileInfoProbeSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MAIN.read_text(encoding="utf-8", errors="replace")
        cls.hop = slice_between(
            cls.text, "bool probe_hop_fetch(", "bool allow_private_validation_skip()")
        cls.authenticated = slice_between(
            cls.text, "long long probe_size_authenticated(",
            "// S6 one sync recheck.")
        cls.replay = slice_between(
            cls.text, "ProbeReplay probe_replay_headers(",
            "struct ProbeHopResult {")
        cls.file_info = slice_between(
            cls.text, "AwaitingPromptOutcome prompt_awaiting_file_info_row(",
            "bool read_system_proxy")
        cls.refresh = slice_between(
            cls.text, "bool refresh_expired_link(",
            "void run_download(")

    def test_file_info_probe_uses_the_job_captured_identity(self):
        self.assertIn("probe_replay_headers(app, row.url, row.headers)",
                      self.file_info)
        self.assertIn("probe_size_authenticated(", self.file_info)
        self.assertIn("probe_proxy_url = app->proxy_url", self.file_info)
        self.assertIn("probe_proxy_bypass = app->proxy_bypass", self.file_info)
        self.assertIn("probe_trusted_manual = row.origin == L\"manual\"",
                      self.file_info)
        # The worker only receives copies; it never dereferences App or Row.
        self.assertIn("std::thread(", self.file_info)
        self.assertNotIn("probe_referer", self.file_info)

    def test_replay_is_same_origin_and_credential_aware(self):
        self.assertIn(
            "capture_parity::same_origin(utf8(original), utf8(current))",
            self.hop)
        self.assertIn("replay_for(current)", self.hop)
        self.assertIn("headers_with_site_login(", self.replay)
        self.assertIn("parse_replay_headers(stored_headers)", self.replay)
        self.assertIn("droppable_header(name)", self.replay)
        self.assertIn(
            "download_redirect::detail::ascii_lower(name) != L\"accept-encoding\"",
            self.replay)
        self.assertIn("header_token_ok(name, value)", self.replay)

    def test_range_is_the_probes_own(self):
        self.assertIn("req.headers = {{L\"Range\", range}};", self.hop)
        self.assertIn("L\"bytes=0-0\"", self.authenticated)
        # Captured Range/If-Range/Host/framing headers are dropped before the
        # hop, so only the generated Range can reach the request.
        self.assertNotIn("L\"bytes=100", self.hop)

    def test_redirects_are_manual_and_refuse_downgrade(self):
        self.assertIn("resolve_redirect_target(", self.hop)
        self.assertIn("from.rfind(\"https://\", 0) == 0", self.hop)
        self.assertIn("to.rfind(\"http://\", 0) == 0", self.hop)
        self.assertIn("kMaxDownloadRedirectHops", self.hop)

    def test_probe_uses_the_configured_proxy_route(self):
        self.assertIn("apply_proxy(session, proxy_url, proxy_bypass)", self.hop)
        self.assertIn("download_route(session, target, proxy_url, proxy_bypass)",
                      self.hop)
        # No silent direct/anonymous fallback for a proxied plan.
        self.assertNotIn("proxy_configured", self.hop)
        self.assertNotIn("proxy_configured", self.authenticated)

    def test_probe_never_logs_or_persists_secrets(self):
        for name, body in (("hop", self.hop),
                           ("authenticated", self.authenticated)):
            for forbidden in ("printf", "OutputDebugString", "MessageBox",
                              "set_setting", "db.", "PostMessage"):
                self.assertNotIn(forbidden, body, name)

    def test_refresh_candidate_drops_old_credentials_cross_origin(self):
        # Candidate probes are built fresh: only the source Referer (and
        # the User-Agent) carry over, and the old Cookie is added back
        # only while the candidate stays on the job URL's origin. Nothing
        # from the old capture is inherited cross-origin.
        self.assertIn(
            'probe_row.headers = L"Referer: " + source', self.refresh)
        self.assertIn(
            "if (capture_parity::same_origin(utf8(row.url), utf8(candidate)))",
            self.refresh)
        self.assertIn("probe_segment_source(app, probe_row", self.refresh)
        self.assertNotIn("probe_row.headers = row.headers", self.refresh)

    def test_hop_by_hop_headers_are_dropped(self):
        header = (ROOT / "native" / "download_redirect.h").read_text(
            encoding="utf-8", errors="replace")
        body = slice_between(header, "inline bool droppable_header(",
                             "inline bool header_token_ok(")
        for name in ("range", "if-range", "host", "content-length",
                     "transfer-encoding", "connection", "proxy-authorization",
                     "expect", "te", "trailer", "keep-alive", "upgrade"):
            self.assertIn(f'key == L"{name}"', body)

    def test_probe_callback_runs_synchronously(self):
        # run_probe_callback calls the callback inline and completes the slot
        # before returning: the worker's by-reference captures cannot dangle.
        header = (ROOT / "native" / "capture_prompt_service.h").read_text(
            encoding="utf-8", errors="replace")
        body = slice_between(header, "inline void run_probe_callback(",
                             "struct PromptRequest {")
        self.assertIn("facts = callback(fields);", body)
        self.assertIn("slot->set(std::move(facts));", body)
        for asynchronous in ("PostMessage", "std::thread", "post("):
            self.assertNotIn(asynchronous, body)


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_protect(plaintext: bytes) -> str:
    """Protect bytes like project code (entropy NULL, flags 0), base64."""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = (
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_DataBlob))
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(plaintext, len(plaintext))
    blob_in = _DataBlob(len(plaintext),
                        ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DataBlob()
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None,
                                   None, 0, ctypes.byref(blob_out)):
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        return base64.b64encode(
            ctypes.string_at(blob_out.pbData, blob_out.cbData)).decode("ascii")
    finally:
        kernel32.LocalFree(blob_out.pbData)


class ProbeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        sent = {name.lower(): value for name, value in self.headers.items()}
        self.server.requests.append((self.path, sent))
        self.server.raw_headers.append((self.path, list(self.headers.items())))
        if self.server.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.server.redirect_to)
            self.end_headers()
            return
        if any(self.headers.get(name) != value
               for name, value in self.server.require.items()):
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(206)
        self.send_header("Content-Range", f"bytes 0-0/{self.server.total}")
        self.send_header("Content-Length", "1")
        self.end_headers()
        self.wfile.write(b"x")

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "isolated native build not supplied")
class FileInfoProbeRuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mydm-s10a-")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "native.sqlite3"
        self.env = dict(os.environ, LOCALAPPDATA=temp.name, APPDATA=temp.name,
                        USERPROFILE=temp.name)
        self.env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
        self.server = self.start_server()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.assertEqual(self.recover(), 0)

    def start_server(self, total=123456):
        server = ThreadingHTTPServer(("127.0.0.1", 0), ProbeHandler)
        server.requests = []
        server.raw_headers = []
        server.require = {}
        server.redirect_to = ""
        server.total = total
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def recover(self):
        return subprocess.run((str(EXE), "--recover", str(self.db)),
                              env=self.env, timeout=60).returncode

    def invoke(self, job):
        run = subprocess.run(
            (str(EXE), "--file-info-probe", str(job), str(self.db)),
            env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout

    def execute(self, sql, parameters=()):
        with closing(sqlite3.connect(self.db)) as connection:
            cursor = connection.execute(sql, parameters)
            connection.commit()
            return cursor

    def insert_job(self, url, headers, origin="manual"):
        return self.execute(
            "INSERT INTO native_jobs(url,filename,path,status,headers,origin) "
            "VALUES(?,?,?,'paused',?,?)",
            (url, "file.bin", str(self.root / "file.bin"), headers,
             origin)).lastrowid

    def set_login(self, url, user=USER, password=PASSWORD):
        blob = dpapi_protect(f"{user}\n{password}".encode())
        self.execute(
            "INSERT OR REPLACE INTO native_settings(key,value) "
            "VALUES('site_logins_v1',?)",
            (json.dumps([{"url": url, "user": user, "blob": blob}]),))

    def assert_no_secret_in_db(self):
        for suffix in ("", "-wal", "-shm"):
            path = pathlib.Path(str(self.db) + suffix)
            if not path.exists():
                continue
            data = path.read_bytes()
            self.assertNotIn(PASSWORD.encode(), data, suffix)
            self.assertNotIn(BASIC.encode(), data, suffix)

    def test_probe_replays_referer_cookie_and_site_login(self):
        referer = self.base + "/page"
        self.set_login(self.base + "/")
        self.server.require = {"Referer": referer,
                               "Cookie": "session=" + COOKIE,
                               "Authorization": "Basic " + BASIC}
        headers = (f"Referer: {referer}\r\n"
                   f"Cookie: session={COOKIE}\r\n"
                   "Range: bytes=100-200\r\n"
                   "If-Range: \"stale\"\r\n"
                   "Host: evil.example\r\n"
                   "Content-Length: 42\r\n"
                   "Accept-Encoding: gzip\r\n")
        job = self.insert_job(self.base + "/file", headers)
        output = self.invoke(job)
        self.assertRegex(output, r"^123456\n?$")
        path, sent = self.server.requests[-1]
        self.assertEqual(path, "/file")
        self.assertEqual(sent.get("range"), "bytes=0-0")
        self.assertNotIn("if-range", sent)
        self.assertNotIn("content-length", sent)
        # The captured Accept-Encoding is dropped; the transport's own
        # identity request header is the only one that may appear.
        self.assertNotEqual(sent.get("accept-encoding"), "gzip")
        self.assertEqual(sent.get("host"), self.base.split("//")[1])
        self.assert_no_secret_in_db()

    def test_redirect_to_other_origin_drops_credentials(self):
        other = self.start_server(total=777)
        self.server.redirect_to = f"http://127.0.0.1:{other.server_port}/moved"
        self.set_login(self.base + "/")
        headers = (f"Referer: {self.base}/page\r\n"
                   f"Cookie: session={COOKIE}\r\n")
        job = self.insert_job(self.base + "/start", headers)
        self.assertEqual(self.invoke(job).strip(), "777")
        first = self.server.requests[0][1]
        self.assertEqual(first.get("cookie"), "session=" + COOKIE)
        self.assertEqual(first.get("authorization"), "Basic " + BASIC)
        second = other.requests[0][1]
        # Captured replay across an origin boundary: the page path is never
        # forwarded, but its origin is (browser-style), while credentials and
        # session headers are dropped entirely.
        self.assertEqual(second.get("referer"), self.base + "/")
        for name in ("cookie", "authorization"):
            self.assertNotIn(name, second)
        self.assertEqual(second.get("range"), "bytes=0-0")

    def test_absent_cookie_gets_no_size(self):
        self.server.require = {"Cookie": "session=" + COOKIE}
        job = self.insert_job(self.base + "/file",
                              f"Referer: {self.base}/page\r\n")
        self.assertEqual(self.invoke(job).strip(), "0")

    def test_differently_cased_duplicate_cookie_is_merged(self):
        # Duplicate detection is case-insensitive: one Cookie header reaches
        # the hop (two would make download_pinned_hop refuse the request).
        job = self.insert_job(self.base + "/file",
                              "Cookie: first=1\r\ncookie: second=2\r\n")
        self.assertEqual(self.invoke(job).strip(), "123456")
        _, raw = self.server.raw_headers[-1]
        cookies = [value for name, value in raw if name.lower() == "cookie"]
        self.assertEqual(len(cookies), 1, cookies)

    def test_probe_uses_configured_proxy_route(self):
        proxy = self.start_server(total=424242)
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('proxy_url',?)",
                     (f"http://127.0.0.1:{proxy.server_port}",))
        self.set_login(self.base + "/")
        job = self.insert_job(
            self.base + "/file",
            f"Referer: {self.base}/page\r\nCookie: session={COOKIE}\r\n")
        self.assertEqual(self.invoke(job).strip(), "424242")
        self.assertEqual(self.server.requests, [])
        self.assertTrue(proxy.requests)
        absolute, sent = proxy.requests[0]
        self.assertEqual(absolute, self.base + "/file")
        self.assertEqual(sent.get("range"), "bytes=0-0")
        self.assertEqual(sent.get("authorization"), "Basic " + BASIC)

    def test_proxy_route_for_browser_origin_still_refuses(self):
        # Existing provenance policy is unchanged: a named proxy route needs
        # trusted manual origin.  The probe refuses rather than going direct.
        proxy = self.start_server(total=424242)
        self.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                     "VALUES('proxy_url',?)",
                     (f"http://127.0.0.1:{proxy.server_port}",))
        job = self.insert_job(self.base + "/file", "", origin="browser")
        self.assertEqual(self.invoke(job).strip(), "0")
        self.assertEqual(self.server.requests, [])
        self.assertEqual(proxy.requests, [])


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "isolated native build not supplied")
class NormalSelfTest(unittest.TestCase):
    def test_normal_self_test(self):
        with tempfile.TemporaryDirectory(prefix="mydm-s10a-selftest-") as temp:
            env = dict(os.environ)
            env.update(LOCALAPPDATA=temp, APPDATA=temp, USERPROFILE=temp,
                       TEMP=temp, TMP=temp)
            proc = subprocess.run(
                [str(EXE), "--self-test", str(pathlib.Path(temp) / "s.sqlite3")],
                env=env, capture_output=True, text=True, timeout=300)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
