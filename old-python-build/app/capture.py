"""Validated browser-capture payloads shared by native and HTTP transports.

The extension and the native messaging host both send the same DTO.  Keeping
the sanitizing rules in one place means credentials can never leak into a log
or into a browser-visible status endpoint by accident.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

# Headers a replayed request may safely carry.  Cookie and Authorization are
# deliberately absent: credentials travel only in the dedicated ``cookies``
# field, which is persisted with the job and never echoed to the browser.
SAFE_HEADERS = {
    "accept", "accept-language", "accept-encoding", "user-agent", "referer",
    "origin", "content-type", "x-requested-with", "x-forwarded-for",
    "sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "sec-ch-ua",
    "sec-ch-ua-mobile", "sec-ch-ua-platform", "upgrade-insecure-requests",
    "cache-control", "pragma",
}
BLOCKED_PREFIXES = ("proxy-", "if-", "x-myDM-", "sec-websocket-")

CAPTURE_FIELDS = (
    "captureId", "method", "url", "originalUrl", "sourceUrl", "referer",
    "tabUrl", "tabTitle", "filename", "mimeType", "fileSize", "status",
    "resourceType", "requestHeaders", "responseHeaders", "cookies",
    "observed", "manual", "manifestBody",
)

_FILENAME_PART = re.compile(r'[<>:"\\|?*\x00-\x1f]')


def clean_filename(name) -> str:
    return _FILENAME_PART.sub("_", str(name or "")).strip().replace("\r", " ").replace(
        "\n", " ")[:180]


def http_url(value) -> str:
    """Return the URL when it is an absolute HTTP(S) URL, else an empty string."""
    text = str(value or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        return ""
    parts = urlsplit(text)
    if not parts.netloc or parts.scheme.lower() not in ("http", "https"):
        return ""
    return text


def safe_headers(value) -> dict[str, str]:
    """Keep only headers that may be replayed; flatten multi-value headers."""
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for name, raw in value.items():
        key = str(name).strip()
        low = key.lower()
        if low in ("cookie", "authorization", "proxy-authorization"):
            continue
        if low in SAFE_HEADERS and not low.startswith(BLOCKED_PREFIXES):
            if isinstance(raw, (list, tuple)):
                raw = ", ".join(str(item) for item in raw)
            result[key] = str(raw)[:2048]
    return result


def _number(value, minimum=0, maximum=10 ** 15):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return max(minimum, min(maximum, int(number)))


def normalize_capture(data: dict) -> dict:
    """Validate and sanitize one capture payload.

    Unknown fields are dropped.  Returns a dict with the same keys for native
    and HTTP callers, or raises ``ValueError`` when the payload cannot describe
    a download at all.
    """
    if not isinstance(data, dict):
        raise ValueError("invalid capture payload")
    source = data.get("data") if isinstance(data.get("data"), dict) else data
    url = http_url(source.get("url") or source.get("finalUrl"))
    if not url:
        raise ValueError("invalid url")
    original = http_url(source.get("originalUrl") or source.get("original_url"))
    page = http_url(source.get("tabUrl") or source.get("page_url"))
    referer = http_url(source.get("referer")) or page
    method = str(source.get("method") or "GET").upper()
    status = _number(source.get("status"))
    size = _number(source.get("fileSize") or source.get("file_size"))
    normalized = {
        "captureId": str(source.get("captureId") or source.get("capture_id") or "")[:128],
        "method": method if method in ("GET", "HEAD", "POST") else "GET",
        "url": url,
        "originalUrl": original,
        "sourceUrl": http_url(source.get("sourceUrl") or source.get("source_url")) or original,
        "referer": referer,
        "tabUrl": page,
        "tabTitle": str(source.get("tabTitle") or source.get("tab_title") or "")[:300],
        "filename": clean_filename(source.get("filename") or ""),
        "mimeType": str(source.get("mimeType") or source.get("mime") or "")[:120],
        "fileSize": size,
        "status": status,
        "resourceType": str(source.get("resourceType") or "")[:40],
        "requestHeaders": safe_headers(source.get("requestHeaders") or source.get("headers")),
        "responseHeaders": safe_headers(source.get("responseHeaders")),
        "cookies": str(source.get("cookies") or "")[:8192],
        "observed": bool(source.get("observed")),
        "manual": bool(source.get("manual")),
        "manifestBody": str(source.get("manifestBody") or "")[:262144],
    }
    if not normalized["manifestBody"].lstrip("\ufeff ").startswith("#EXTM3U"):
        normalized["manifestBody"] = ""
    return normalized


def is_public_url(url: str) -> bool:
    """Reject loopback/link-local/private hosts and non-HTTP schemes for probes."""
    text = http_url(url)
    if not text:
        return False
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    if not host or host in ("localhost", "localhost.localdomain"):
        return False
    try:
        for family, _, _, _, address in socket.getaddrinfo(
                host, parts.port or None, type=socket.SOCK_STREAM):
            ip = ipaddress.ip_address(address[0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved \
                    or ip.is_multicast or ip.is_unspecified:
                return False
    except (OSError, ValueError):
        return False
    return True
