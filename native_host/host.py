"""Native messaging host for the MyDM Chromium extension.

Chrome/Edge start this process and exchange length-prefixed JSON over stdio.
Every request is forwarded to the desktop app's local IPC server so both
transport paths (native messaging and HTTP fallback) share one download engine
and one validated capture contract.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import urllib.request

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from app.capture import CAPTURE_FIELDS, normalize_capture  # noqa: E402

CONFIG_PATH = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "MyDM", "config.json",
)

# Explicit action -> (method, path).  An incoming string never chooses an
# arbitrary route: unknown actions are rejected.
ROUTES = {
    "ping": ("GET", "/ping"),
    "sync": ("GET", "/sync"),
    "status": ("GET", "/status"),
    "config": ("GET", "/config"),
    "enqueue": ("POST", "/enqueue"),
    "media": ("POST", "/media"),
    "batch": ("POST", "/batch"),
    "streamSizes": ("POST", "/stream-sizes"),
    "probe": ("POST", "/probe"),
    "fileInfo": ("POST", "/file-info"),
    "control": ("POST", "/control"),
    "globalSpeed": ("POST", "/global-speed"),
    "queues": ("POST", "/queues"),
}

CAPTURE_ACTIONS = {"enqueue", "media"}
SIMPLE_BODIES = {
    "streamSizes": ("url", "referer"),
    "probe": ("urls", "referer"),
    "fileInfo": ("url", "filename", "title", "mime", "referer", "cookies",
                 "source_url", "page_url"),
    "control": ("id", "action", "url", "headers", "rate"),
    "globalSpeed": ("rate",),
    "queues": ("name", "limit"),
}


def app_url() -> str:
    port = 20260
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            port = json.load(fh).get("port", port)
    except Exception:
        pass
    return f"http://127.0.0.1:{port}"


def read_message():
    raw = sys.stdin.buffer.read(4)
    if not raw:
        return None
    (length,) = struct.unpack("<I", raw)
    if length <= 0 or length > 4 * 1024 * 1024:
        raise ValueError("invalid message length")
    data = b""
    while len(data) < length:
        piece = sys.stdin.buffer.read(length - len(data))
        if not piece:
            break
        data += piece
    return json.loads(data.decode("utf-8"))


def write_message(obj: dict) -> None:
    data = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


def request(method: str, path: str, body: dict | None = None) -> dict:
    payload = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    headers = {"Content-Type": "application/json"}
    req = urllib.request.Request(app_url() + path, data=payload,
                                 headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def _capture_body(message: dict) -> dict:
    body = {key: message.get(key) for key in CAPTURE_FIELDS}
    # Older extensions sent ``headers``/``cookies`` separately.
    if not body.get("requestHeaders") and message.get("headers"):
        body["requestHeaders"] = message["headers"]
    return normalize_capture(body)


def handle(message: dict) -> dict:
    action = str(message.get("action") or "")
    route = ROUTES.get(action)
    if not route:
        return {"ok": False, "error": "unknown action"}
    method, path = route
    if action in CAPTURE_ACTIONS:
        answer = request(method, path, _capture_body(message))
        return {
            "ok": bool(answer.get("ok")),
            "taskId": answer.get("id"),
            "filename": answer.get("filename"),
            "error": answer.get("error"),
        }
    if action == "batch":
        items = message.get("items") or []
        if not isinstance(items, list):
            return {"ok": False, "error": "invalid items"}
        normalized = []
        for entry in items[:200]:
            if not isinstance(entry, dict):
                continue
            try:
                normalized.append(normalize_capture(entry))
            except ValueError:
                continue
        answer = request(method, path, {"items": normalized,
                                        "tabUrl": message.get("tabUrl") or "",
                                        "tabTitle": message.get("tabTitle") or ""})
        return {"ok": bool(answer.get("ok")), "items": answer.get("items", []),
                "error": answer.get("error")}
    if method == "GET":
        return {"ok": True, **request(method, path)}
    body = {key: message.get(key) for key in SIMPLE_BODIES.get(action, ())}
    answer = request(method, path, body)
    result = {"ok": bool(answer.get("ok", True)), **answer}
    if "id" in answer:
        result.pop("id", None)
    return result


def main() -> None:
    while True:
        try:
            message = read_message()
        except Exception:
            break
        if message is None:
            break
        msg_id = message.get("id")
        try:
            result = handle(message)
        except Exception as exc:  # noqa: BLE001 - report errors to the extension
            result = {"ok": False, "error": str(exc)}
        result["id"] = msg_id
        write_message(result)


if __name__ == "__main__":
    main()
