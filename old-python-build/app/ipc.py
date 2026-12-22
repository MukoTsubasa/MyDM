"""Local HTTP IPC used by the browser extension to talk to the running app.

The listener is bound to loopback only.  Requests are additionally checked
against the Host and Origin headers so a web page (including one that reaches
loopback through DNS rebinding) cannot read or mutate downloads.  Native
messaging (see ``native_host/``) forwards to these same endpoints.

Browser-visible responses deliberately contain no URLs, signed tokens,
credentials, local paths or private preferences.
"""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from app.capture import is_public_url, normalize_capture
from core.policy import allowed as capture_allowed

MAX_BODY = 256 * 1024
MAX_BATCH_BODY = 4 * 1024 * 1024
MAX_BATCH_ITEMS = 200


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects to loopback/private addresses (SSRF via redirect)."""

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if not is_public_url(newurl):
            raise urllib.error.URLError("redirect to a private address blocked")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


_SAFE_OPENER = urllib.request.build_opener(_SafeRedirect)


def _probe_size(item: tuple[str, str]) -> tuple[str, int]:
    url, referer = item
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Range": "bytes=0-0",
        "Accept-Encoding": "identity",
    }
    if referer:
        headers["Referer"] = referer
    try:
        with _SAFE_OPENER.open(
                urllib.request.Request(url, headers=headers), timeout=3) as response:
            content_range = response.headers.get("Content-Range", "")
            if "/" in content_range:
                return url, int(content_range.rsplit("/", 1)[-1])
            length = response.headers.get("Content-Length", "")
            return url, int(length) if length.isdigit() else 0
    except Exception:
        return url, 0


class IPCServer:
    def __init__(self, engine, port: int = 20260, host: str = "127.0.0.1",
                 on_file_info=None, config: dict | None = None, on_capture=None):
        self.engine = engine
        self.port = port
        self.host = host
        self.on_file_info = on_file_info
        self.on_capture = on_capture
        self.config = config if config is not None else {}
        self.httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MyDM-IPC/1.0"

            def log_message(self, fmt, *args):  # keep the console tidy
                pass

            def _origin_allowed(self, origin: str | None) -> bool:
                if not origin:
                    return True  # native host and local tools send no Origin
                origin = origin.strip().rstrip("/")
                low = origin.lower()
                if low.startswith(("chrome-extension://", "moz-extension://")):
                    return True
                allowed_hosts = (f"http://127.0.0.1:{app.port}",
                                 f"http://localhost:{app.port}",
                                 f"https://127.0.0.1:{app.port}",
                                 f"https://localhost:{app.port}")
                return low in allowed_hosts

            def _host_allowed(self) -> bool:
                host = (self.headers.get("Host") or "").strip().lower()
                expected = {f"{app.host}:{app.port}".lower(),
                            f"127.0.0.1:{app.port}".lower(),
                            f"localhost:{app.port}".lower(),
                            f"[::1]:{app.port}".lower()}
                return host in expected

            def _guard(self) -> bool:
                origin = self.headers.get("Origin")
                if not self._host_allowed() or not self._origin_allowed(origin):
                    # Drain a small body first; otherwise the client can see a
                    # connection reset instead of the HTTP 403 response.
                    try:
                        length = int(self.headers.get("Content-Length", 0))
                        if 0 < length <= MAX_BATCH_BODY + 1024:
                            self.rfile.read(length)
                    except (TypeError, ValueError, OSError):
                        pass
                    self._send(403, {"ok": False, "error": "forbidden origin"})
                    return False
                return True

            def _send(self, code: int, payload, content_type="application/json"):
                body = (payload if isinstance(payload, bytes)
                        else json.dumps(payload).encode("utf-8"))
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                origin = self.headers.get("Origin")
                if origin and self._origin_allowed(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers",
                                     "Content-Type, X-MyDM-Extension")
                    self.send_header("Vary", "Origin")
                self.end_headers()
                self.wfile.write(body)

            def _body(self, limit: int = MAX_BODY):
                try:
                    length = int(self.headers.get("Content-Length", 0))
                except (TypeError, ValueError):
                    length = -1
                if length < 0 or length > MAX_BATCH_BODY + 1024:
                    self.close_connection = True
                    self._send(413, {"ok": False, "error": "request too large"})
                    return None
                raw = self.rfile.read(length)
                if length > limit:
                    self._send(413, {"ok": False, "error": "request too large"})
                    return None
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    data = {}
                if not isinstance(data, dict):
                    self._send(400, {"ok": False, "error": "invalid body"})
                    return None
                return data

            def _sync_payload(self) -> dict:
                config = app.config

                def tokens(key: str) -> list[str]:
                    return str(config.get(key, "")).replace(",", " ").split()

                def patterns(key: str) -> list[str]:
                    return [line.strip() for line in
                            str(config.get(key, "")).splitlines() if line.strip()]

                return {
                    "enabled": True,
                    "allowed_extensions": tokens("allowed_extensions"),
                    "blocked_sites": tokens("blocked_sites"),
                    "blocked_urls": tokens("blocked_urls"),
                    # Config-driven capture classification (extension/classify.js).
                    # Empty lists keep the extension's built-in defaults.
                    "media_exts": tokens("media_exts"),
                    "segment_exts": tokens("segment_exts"),
                    "manifest_exts": tokens("manifest_exts"),
                    "manifest_types": tokens("manifest_types"),
                    "media_types": tokens("media_types"),
                    "url_patterns": patterns("url_patterns"),
                    "noise_paths": tokens("noise_paths"),
                    "appVersion": "1.0.0",
                    "policyVersion": 1,
                }

            def do_OPTIONS(self):
                if not self._guard():
                    return
                self._send(204, b"")

            def do_GET(self):
                if not self._guard():
                    return
                path = urlparse(self.path).path
                if path == "/ping":
                    self._send(200, {"ok": True, "name": "MyDM"})
                elif path == "/sync":
                    self._send(200, self._sync_payload())
                elif path == "/status":
                    self._send(200, {
                        # URLs may contain signed tokens and source-page data.
                        "tasks": [
                            {key: task.get(key) for key in
                             ("id", "filename", "status", "progress", "queue")}
                            for task in app.engine.list_tasks()
                        ],
                        "config": {
                            "threads": app.engine.threads,
                            "allowed_extensions": app.config.get("allowed_extensions", ""),
                            "blocked_sites": app.config.get("blocked_sites", ""),
                            "blocked_urls": app.config.get("blocked_urls", ""),
                            "show_file_info": app.config.get("show_file_info", True),
                            "show_queue_panel": app.config.get("show_queue_panel", False),
                            "force_key": app.config.get("force_key", "ctrl"),
                            "prevent_key": app.config.get("prevent_key", "alt"),
                        },
                        "queues": app.engine.queues,
                        "global_speed": app.engine.rate_limiter.global_bucket.rate,
                    })
                elif path == "/config":
                    # Only publish browser-capture settings, never login blobs,
                    # proxy details, local paths or other private preferences.
                    self._send(200, {
                        key: app.config.get(key, default) for key, default in (
                            ("allowed_extensions", ""),
                            ("blocked_sites", ""),
                            ("blocked_urls", ""),
                            ("force_key", "ctrl"),
                            ("prevent_key", "alt"),
                            ("show_file_info", True),
                        )
                    })
                elif path in ("/", "/index.html"):
                    self._send(200, _STATUS_PAGE.encode("utf-8"), "text/html; charset=utf-8")
                else:
                    self._send(404, {"error": "not found"})

            def _add_capture(self, data: dict, *, media: bool = False):
                try:
                    capture = normalize_capture(data)
                except ValueError as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                    return None
                okay, reason = capture_allowed(
                    app.config, capture["url"], capture["filename"])
                if not okay:
                    self._send(403, {"ok": False, "error": reason})
                    return None
                if app.on_capture:
                    waiting_task = app.on_capture(capture, False)
                    if waiting_task is not None:
                        return waiting_task, capture
                headers = dict(capture["requestHeaders"])
                if capture["referer"]:
                    headers["Referer"] = capture["referer"]
                if capture["cookies"]:
                    headers["Cookie"] = capture["cookies"]
                task = app.engine.add(
                    url=capture["url"], filename=capture["filename"] or None,
                    headers=headers,
                    media=media or bool(capture["mimeType"].startswith(
                        ("video/", "audio/")) or "mpegurl" in capture["mimeType"]),
                    source_url=(capture["sourceUrl"] or capture["referer"]),
                    queue_name="Default", category="General",
                    description=capture["tabTitle"][:200],
                    capture_id=capture["captureId"],
                )
                return task, capture

            def do_POST(self):
                if not self._guard():
                    return
                path = urlparse(self.path).path
                if path in ("/enqueue", "/media"):
                    data = self._body()
                    if data is None:
                        return
                    result = self._add_capture(
                        data, media=path == "/media")
                    if result:
                        task, _ = result
                        self._send(200, {"ok": True, "id": task.id,
                                         "filename": task.filename})
                elif path == "/batch":
                    data = self._body(MAX_BATCH_BODY)
                    if data is None:
                        return
                    items = data.get("items")
                    if not isinstance(items, list) or len(items) > MAX_BATCH_ITEMS:
                        self._send(400, {"ok": False, "error": "invalid batch"})
                        return
                    results = []
                    for entry in items:
                        try:
                            result = self._add_capture(entry)
                            if result:
                                task, _ = result
                                results.append({"ok": True, "id": task.id,
                                                "filename": task.filename})
                            else:
                                results.append({"ok": False})
                        except Exception as exc:  # one bad item must not drop the rest
                            results.append({"ok": False, "error": str(exc)[:100]})
                    self._send(200, {"ok": any(item["ok"] for item in results),
                                     "items": results})
                elif path == "/sync":
                    self._body(4096)  # drain a POST fallback body if present
                    self._send(200, self._sync_payload())
                elif path in ("/stream-sizes", "/probe"):
                    data = self._body()
                    if data is None:
                        return
                    if path == "/stream-sizes":
                        url = data.get("url", "")
                        if not is_public_url(url):
                            self._send(403, {"ok": False, "error": "private host blocked",
                                             "items": []})
                            return
                        from core.linkrefresh import estimate_stream_sizes
                        try:
                            items = estimate_stream_sizes(
                                url, {"User-Agent": "Mozilla/5.0",
                                      "Referer": data.get("referer", "")})
                            items = [item for item in items
                                     if is_public_url(item.get("url", ""))]
                            self._send(200, {"ok": True, "items": items})
                        except Exception as exc:
                            self._send(200, {"ok": False, "error": str(exc), "items": []})
                    else:
                        urls = [u for u in (data.get("urls") or [])
                                if isinstance(u, str) and is_public_url(u)][:12]
                        referer = data.get("referer") or ""
                        with ThreadPoolExecutor(
                                max_workers=min(6, max(1, len(urls)))) as pool:
                            results = dict(pool.map(
                                _probe_size, [(u, referer) for u in urls]))
                        self._send(200, {"ok": True, "sizes": results})
                elif path == "/file-info":
                    data = self._body()
                    if data is None:
                        return
                    if app.on_capture:
                        try:
                            candidate = normalize_capture(data)
                        except ValueError:
                            candidate = None
                        task = app.on_capture(candidate, True) if candidate else None
                        if task is not None:
                            self._send(200, {"ok": True, "id": task.id,
                                             "accepted_for_display": False,
                                             "download_persisted": True})
                            return
                    if app.on_file_info:
                        app.on_file_info(data)
                    # The UI callback has only *accepted* the request for
                    # display; the download is persisted after user approval.
                    self._send(200, {"ok": True, "accepted_for_display": True,
                                     "download_persisted": False})
                elif path == "/control":
                    data = self._body()
                    if data is None:
                        return
                    ok = app.engine.control(
                        str(data.get("id", "")), str(data.get("action", "")),
                        url=data.get("url"), headers=data.get("headers"),
                        rate=data.get("rate"),
                    )
                    self._send(200 if ok else 404, {"ok": ok})
                elif path == "/global-speed":
                    data = self._body()
                    if data is None:
                        return
                    app.engine.set_global_speed(float(data.get("rate") or 0))
                    self._send(200, {"ok": True})
                elif path == "/queues":
                    data = self._body()
                    if data is None:
                        return
                    if data.get("name"):
                        app.engine.create_queue(str(data["name"]),
                                                int(data.get("limit") or 3))
                    self._send(200, {"ok": True, "queues": app.engine.queues})
                elif path == "/categories":
                    self._send(200, {"ok": True,
                                     "rules": app.engine.category_router.rules})
                else:
                    self._send(404, {"error": "not found"})

        self._handler = Handler

    def start(self) -> bool:
        try:
            self.httpd = ThreadingHTTPServer((self.host, self.port), self._handler)
        except OSError:
            return False  # port already in use -> another instance is running
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True,
                                        name="ipc-server")
        self._thread.start()
        return True

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    @property
    def address(self) -> str:
        return f"http://{self.host}:{self.port}"


_STATUS_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>MyDM</title><style>
body{font:14px system-ui;margin:32px;background:#12161c;color:#e6e8eb}
h1{margin-top:0}.pill{display:inline-block;padding:3px 9px;border-radius:99px;
background:#224;color:#9cf}.card{background:#1b212a;padding:14px 18px;border-radius:10px;margin:10px 0}
</style></head><body><h1>MyDM</h1>
<p>The desktop engine is <span class="pill">running</span> and listening on this address.</p>
<p>You can close this tab. Downloads captured by the browser extension will appear in the app.</p>
<div id="list"></div><script>
fetch('/status').then(r=>r.json()).then(d=>{
  const list = document.getElementById('list');
  if (!d.tasks.length) list.textContent = 'No downloads yet.';
  for (const t of d.tasks) {
    const card = document.createElement('div');
    card.className = 'card';
    card.textContent = `${t.filename} — ${Math.round(t.progress*100)}% · ${t.status}`;
    list.appendChild(card);
  }
});</script></body></html>"""
