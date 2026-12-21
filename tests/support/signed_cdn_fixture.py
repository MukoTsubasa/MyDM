"""Reusable signed-CDN loopback fixture with independent behaviour switches.

All origins are loopback. The fixture never names a real site and its counters
hold only booleans/counts, never URLs, tokens, cookies or header values.
"""
import base64
from collections import Counter
from dataclasses import dataclass
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SIX_MB = 6 * 1024 * 1024
ETAG = '"fixture-signed-6mb"'
LM = "Wed, 18 Nov 2026 23:41:52 GMT"
TITLE = "Fixture Title | Extra"
EXPECTED_NAME = "Fixture Title - Extra.mp4"
DURABLE_TOKEN = (
    "o6KMsAlshbYnyG1j1I6nhzhNO3W_NhiKINmNd2WBoOh8XespWbENTA3soKaFNwCLerFjry"
    "H6mD5yGvuGAlSaUiXKlcYq8iHTXoLVVicyTQgvx_MtaUY4AfsYU5kEIfA")
CDN_FILE = (
    "lJnLXOgzcoqsxmvYGb4Xy90x_7cS6M7xTChOUR-KTfBZUB6vFBhpsD8tyqyiHp9I8cYiDuy"
    "wtFEVRaomjc62xJ4CbFsjZfpk2xeVWdb3sXN2KPb1J3kWqUOXFIyxLZ5X8rkIG0kcCLkCNwp")
IDENTITY = "1562c64d7683cde45e184d37701758a3c0119"
CD_NAME = IDENTITY + ".mp4"


@dataclass
class Mode:
    """Independent switches; the default is the original M1 shape."""
    cookie_gate: bool = False          # M2: durable hop needs the page cookie
    single_use_token: bool = False     # M3: one use per signed token
    require_ua_origin: bool = False    # M4: CDN checks UA + Origin
    multi_hop: bool = False            # M5: durable -> A -> B -> signed
    no_validators: bool = False        # M6: no ETag/Last-Modified
    no_etag: bool = False             # send Last-Modified only
    ignore_range: bool = False         # M7: always 200, no Accept-Ranges
    connection_cap: int = 0            # M8: 0 = unlimited
    drop_after: int = 0                # M9: close once after N body bytes
    token_ttl: int = 3600              # M10: signed-token lifetime
    throttle_bps: int = 0             # M10: body bytes/second
    static_page: bool = True          # M11: link present in static HTML
    cap_refusal_403: bool = False      # M13: over the cap answer 403, no Retry-After
    refuse_segments_for: float = 0.0   # M14: 403 every non-zero-range request
                                      #      for this many seconds
    retry_after_once: int = 0          # M15: first non-zero-range request gets
                                      #      403 + Retry-After seconds


def acctoken(expires, nonce=0):
    raw = f"{IDENTITY}|{expires}|145500|fixture.test|1|{nonce}|deadbeef"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _token_expiry(token):
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        return int(raw.decode().split("|")[1])
    except Exception:
        return 0


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, code, body=b"", headers=None):
        self.send_response(code)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _count(self, name, amount=1):
        server = self.server
        with server.lock:
            server.counters[name] += amount

    def _validators(self):
        if self.server.mode.no_validators:
            return {}
        out = {"ETag": ETAG, "Last-Modified": LM}
        if self.server.mode.no_etag:
            out.pop("ETag")
        return out

    def _serve_body(self, data, start, end):
        server = self.server
        position = start
        while position <= end:
            stop = min(position + 16384, end + 1)
            expiry = getattr(self, "token_expiry", 0)
            if expiry and time.time() > expiry:
                with server.lock:
                    close_now = not server.expiry_closed
                    server.expiry_closed = True
                if close_now:
                    self._count("cdn_expired_mid")
                    self.close_connection = True
                    return
            if server.mode.drop_after and not server.drop_done and \
                    position + (stop - position) > server.mode.drop_after:
                stop = max(position, server.mode.drop_after)
                if stop > position:
                    try:
                        self.wfile.write(data[position:stop])
                        self.wfile.flush()
                    except OSError:
                        pass
                with server.lock:
                    server.drop_done = True
                self._count("drops")
                self.close_connection = True
                return
            try:
                self.wfile.write(data[position:stop])
                self.wfile.flush()
            except OSError:
                return
            amount = stop - position
            position = stop
            if server.mode.throttle_bps:
                time.sleep(amount / server.mode.throttle_bps)

    def do_GET(self):
        server = self.server
        mode = server.mode
        parsed = urlparse(self.path)
        port = server.server_port
        if parsed.path == "/watch":
            self._count("page_hits")
            durable = (f"http://127.0.0.1:{port}/get_file/0/{DURABLE_TOKEN}"
                       ".mp4/?v-acctoken=abc")
            link = (f"<script>var flashvars = {{ video_url: '{durable}', "
                    f"postfix: '.mp4' }};</script>") if mode.static_page else ""
            body = (
                f"<html><head><title>{TITLE}</title></head><body>"
                f"<h1>{TITLE}</h1>{link}</body></html>"
            ).encode()
            headers = {"Content-Type": "text/html"}
            if mode.cookie_gate:
                headers["Set-Cookie"] = "fixture=1; Path=/"
            self._send(200, body, headers)
            return
        if parsed.path.startswith("/get_file/"):
            if not self.headers.get("Referer"):
                self._count("durable_no_referer")
                self._send(403)
                return
            if mode.cookie_gate and self.headers.get("Cookie") != "fixture=1":
                self._count("durable_no_cookie")
                self._send(403)
                return
            self._count("durable_hits")
            with server.lock:
                server.token_serial += 1
                nonce = server.token_serial
            expires = int(time.time()) + mode.token_ttl
            signed = (f"http://localhost:{port}/remote_control.php"
                      f"?file={CDN_FILE}.mp4&acctoken={acctoken(expires, nonce)}")
            if mode.multi_hop:
                self._send(302, b"", {"Location": f"http://127.0.0.1:{port}/hop_a"})
            else:
                self._send(302, b"", {"Location": signed})
            return
        if parsed.path in ("/hop_a", "/hop_b"):
            if not self.headers.get("Referer"):
                self._count("hop_no_referer")
                self._send(403)
                return
            self._count("hop_hits")
            target = "/hop_b" if parsed.path == "/hop_a" else \
                ("/remote_control.php?file=" + CDN_FILE + ".mp4&acctoken=" +
                 acctoken(int(time.time()) + mode.token_ttl, 0))
            self._send(302, b"", {
                "Location": (f"http://127.0.0.1:{port}{target}"
                             if parsed.path == "/hop_a" else
                             f"http://localhost:{port}{target}")})
            return
        if parsed.path == "/remote_control.php":
            with server.lock:
                # Peak measures connections actually being served. A request
                # refused with 429 is not admitted, so it must not inflate the
                # peak (several can be refused before the first one returns).
                over = bool(mode.connection_cap) and \
                    server.active >= mode.connection_cap
                if not over:
                    server.active += 1
                    server.peak = max(server.peak, server.active)
            try:
                if over:
                    if mode.cap_refusal_403:
                        # M13: a per-connection CDN limit answered with a
                        # plain 403, no Retry-After.
                        self._count("cdn_403_cap")
                        self._send(403)
                    else:
                        self._count("cdn_429")
                        self._send(429, b"", {"Retry-After": "1"})
                    return
                if mode.refuse_segments_for:
                    match0 = re.match(r"bytes=(\d+)-",
                                      self.headers.get("Range") or "")
                    if match0 and int(match0.group(1)) > 0:
                        # M14: every segment request is refused for a window,
                        # so no worker can feed the stall clock.
                        with server.lock:
                            if server.segment_refuse_until == 0:
                                server.segment_refuse_until = (
                                    time.time() + mode.refuse_segments_for)
                            refuse = time.time() < server.segment_refuse_until
                        if refuse:
                            self._count("cdn_403_segments")
                            self._send(403)
                            return
                if mode.retry_after_once:
                    match0 = re.match(r"bytes=(\d+)-",
                                      self.headers.get("Range") or "")
                    if match0 and int(match0.group(1)) > 0:
                        with server.lock:
                            retry = not server.retry_after_done
                            server.retry_after_done = True
                        if retry:
                            # M15: busy answer with an explicit wait.
                            self._count("cdn_403_retry_after")
                            self._send(403, b"", {
                                "Retry-After": str(mode.retry_after_once)})
                            return
                if self.headers.get("Cookie"):
                    self._count("cdn_cookie_seen")
                if mode.require_ua_origin:
                    origin = self.headers.get("Origin", "")
                    expected = f"http://127.0.0.1:{port}"
                    if not self.headers.get("User-Agent") or origin != expected:
                        self._count("cdn_bad_ua_origin")
                        self._send(403)
                        return
                    self._count("cdn_ua_origin_ok")
                if not self.headers.get("Referer"):
                    self._count("cdn_no_referer")
                    self._send(403)
                    return
                token = parse_qs(parsed.query).get("acctoken", [""])[0]
                if _token_expiry(token) <= int(time.time()):
                    self._count("cdn_expired")
                    self._send(403, b"", {"X-Edge-Auth-Status": "expired"})
                    return
                if mode.token_ttl < 3600:
                    self.token_expiry = _token_expiry(token)
                if mode.single_use_token:
                    with server.lock:
                        reused = token in server.used_tokens
                        server.used_tokens.add(token)
                    if reused:
                        self._count("cdn_reused")
                        self._send(403)
                        return
                self._count("cdn_hits")
                data = server.body
                total = len(data)
                match = re.match(r"bytes=(\d+)-(\d*)",
                                 self.headers.get("Range") or "")
                if match and not mode.ignore_range:
                    start = int(match.group(1))
                    end = min(int(match.group(2)) if match.group(2) else total - 1,
                              total - 1)
                    self.send_response(206)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Range",
                                     f"bytes {start}-{end}/{total}")
                    self.send_header("Accept-Ranges", "bytes")
                    for key, value in self._validators().items():
                        self.send_header(key, value)
                    self.send_header(
                        "Content-Disposition", f'inline; filename="{CD_NAME}"')
                    self.send_header("Content-Length", str(end - start + 1))
                    self.end_headers()
                    self._serve_body(data, start, end)
                    return
                headers = {
                    "Content-Type": "video/mp4",
                    "Content-Disposition": f'inline; filename="{CD_NAME}"',
                }
                if not mode.ignore_range:
                    headers["Accept-Ranges"] = "bytes"
                headers.update(self._validators())
                self.send_response(200)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self._serve_body(data, 0, total - 1)
                return
            finally:
                if not over:
                    with server.lock:
                        server.active -= 1
        self._send(404)


class _DualStackServer(ThreadingHTTPServer):
    """Loopback fixture reachable as both 127.0.0.1 and ::1.

    The signed-CDN URLs use ``localhost`` while the durable/page URLs use
    ``127.0.0.1``. Windows resolves localhost to ::1 first, so an IPv4-only
    fixture times out on CI even though both names mean loopback.
    """

    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server(body=None, mode=None):
    server = _DualStackServer(("::", 0), _Handler)
    server.mode = mode or Mode()
    server.body = body if body is not None else \
        bytes((i * 7) % 251 for i in range(SIX_MB))
    server.counters = Counter()
    server.lock = threading.Lock()
    server.used_tokens = set()
    server.token_serial = 0
    server.drop_done = False
    server.expiry_closed = False
    server.refuse_403_done = False
    server.retry_after_done = False
    server.segment_refuse_until = 0.0
    server.active = 0
    server.peak = 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def watch_url(server):
    return f"http://127.0.0.1:{server.server_port}/watch"


def durable_url(server):
    return (f"http://127.0.0.1:{server.server_port}/get_file/0/"
            f"{DURABLE_TOKEN}.mp4/?v-acctoken=abc")


def expired_url(server):
    return (f"http://localhost:{server.server_port}/remote_control.php"
            f"?file={CDN_FILE}.mp4&acctoken={acctoken(int(time.time()) - 10)}")


def counters(server):
    with server.lock:
        return dict(server.counters)
