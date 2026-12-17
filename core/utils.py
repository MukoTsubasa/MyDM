"""Filesystem, HTTP and filename-resolution helpers.

The resolver implements the precedence pipeline from the blueprint (section 3):

    Content-Disposition filename*  (RFC 5987/8187)
      > Content-Disposition filename
      > final redirected URL path
      > original URL path
      > fallback stem + Content-Type extension

followed by traversal stripping, Windows-safe sanitisation, reserved-name
guards and duplicate-file numbering (including multi-part extensions such as
``.tar.gz``).
"""

from __future__ import annotations

import mimetypes
import os
import re
import json
import time
import unicodedata
from email.header import decode_header, make_header
from email.message import Message
from urllib.parse import unquote, unquote_to_bytes, urlparse

APPDATA_DIR = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")), "MyDM"
)

# Illegal NTFS characters, control characters, and Unicode bidi overrides
# (U+202A-U+202E, U+2066-U+2069) that can disguise a file's real extension.
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]')
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$")
_KNOWN_EXT = re.compile(r"(\.(?:tar\.(?:gz|bz2|xz|zst)|(?:tar|zip|rar|7z)))$", re.I)

CONTENT_TYPE_EXTENSIONS = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
    "application/gzip": ".gz",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "text/html": ".html",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/quicktime": ".mov",
    "application/octet-stream": ".bin",
}


# --------------------------------------------------------------------------- #
# basic helpers (kept for backwards compatibility)
# --------------------------------------------------------------------------- #
def safe_filename(name: str, max_len: int = 180) -> str:
    """Sanitise a server-supplied name into a safe Windows filename."""
    name = unquote(str(name))
    name = unicodedata.normalize("NFKC", name)
    name = name.replace("\\", "/")
    name = name.rsplit("/", 1)[-1]           # strip any path traversal
    if name in (".", ".."):
        name = ""
    name = _BAD_CHARS.sub("_", name)
    name = re.sub(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", r"_\1", name)
    name = name.strip(" .")
    name = re.sub(r"\s+", " ", name)
    return name[:max_len] or "download"


def filename_from_url(url: str) -> str:
    path = urlparse(url).path
    base = os.path.basename(path.rstrip("/"))
    return safe_filename(base) if base else "download"


def filename_from_content_disposition(header: str | None) -> str | None:
    """Parse Content-Disposition with proper filename* charset decoding."""
    if not header:
        return None
    message = Message()
    message["content-disposition"] = header
    params: dict[str, str] = {}
    for key, value in message.get_params(header="content-disposition")[1:]:
        if isinstance(value, (tuple, list)):
            # email.message already decoded filename* into (charset, lang, value)
            params[key + "*"] = "'".join(str(p) for p in value)
            params[key] = str(value[-1])
        else:
            params[key] = str(value)

    extended = params.get("filename*")
    if extended and "%" in extended:
        decoded = _decode_extended(extended)
        if decoded:
            return safe_filename(decoded)
    filename = params.get("filename")
    if filename:
        # email.message has already decoded filename* into this key when present.
        decoded = unquote(filename) if "%" in filename else _decode_legacy(filename)
        if decoded:
            return safe_filename(decoded)
    return None


def _decode_extended(value: str) -> str | None:
    """Decode ``charset'language'percent-encoded`` (RFC 5987/8187)."""
    parts = value.split("'", 2)
    if len(parts) != 3:
        return None
    charset, _language, encoded = parts
    if "%" not in encoded:
        return encoded
    try:
        return unquote_to_bytes(encoded).decode(charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):
        try:
            return unquote(encoded)
        except Exception:
            return None


def sniff_extension(first_bytes: bytes | None) -> str:
    """Infer an extension from magic bytes (expanded blueprint §3.3)."""
    if not first_bytes:
        return ""
    signatures = (
        (b"%PDF-", ".pdf"), (b"PK\x03\x04", ".zip"), (b"\x1f\x8b", ".gz"),
        (b"7z\xbc\xaf\x27\x1c", ".7z"), (b"Rar!\x1a\x07", ".rar"),
        (b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"),
        (b"GIF87a", ".gif"), (b"GIF89a", ".gif"), (b"MZ", ".exe"),
        (b"#EXTM3U", ".m3u8"), (b"ID3", ".mp3"), (b"OggS", ".ogg"),
        (b"fLaC", ".flac"),
    )
    for signature, extension in signatures:
        if first_bytes.startswith(signature):
            return extension
    if len(first_bytes) >= 12 and first_bytes[4:8] == b"ftyp":
        return ".mp4"
    if first_bytes[:4] == b"RIFF" and first_bytes[8:12] == b"WAVE":
        return ".wav"
    return ""


def _decode_legacy(value: str) -> str:
    """Unquote a quoted-string; repair RFC 2047 and mojibake/percent encoding."""
    value = value.strip()
    if "=?" in value and "?=" in value:
        try:
            value = str(make_header(decode_header(value)))
        except Exception:
            pass
    if len(value) >= 2 and value[0] == value[-1] == '"':
        inner = value[1:-1]
        buffer = []
        escaped = False
        for char in inner:
            if escaped:
                buffer.append(char)
                escaped = False
            elif char == "\\":
                escaped = True
            else:
                buffer.append(char)
        value = "".join(buffer)
    if any(ord(c) > 127 for c in value):
        try:
            return value.encode("latin-1").decode("utf-8")
        except (UnicodeError, LookupError):
            return value
    return value


def content_type_extension(content_type: str | None) -> str:
    """Map a Content-Type header to a file extension (no extension if unknown)."""
    if not content_type:
        return ""
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in CONTENT_TYPE_EXTENSIONS:
        return CONTENT_TYPE_EXTENSIONS[mime]
    guessed = mimetypes.guess_extension(mime) or ""
    return "" if guessed == ".py" else guessed


def resolve_filename(
    *,
    content_disposition: str | None = None,
    final_url: str | None = None,
    original_url: str | None = None,
    content_type: str | None = None,
    preferred: str | None = None,
    first_bytes: bytes | None = None,
) -> str:
    """Resolve the best filename using the blueprint's precedence pipeline."""
    if preferred:
        return safe_filename(preferred)

    name = filename_from_content_disposition(content_disposition)
    if not name and final_url:
        path = urlparse(final_url).path.rstrip("/")
        base = os.path.basename(path)
        if base:
            name = safe_filename(unquote(base))
    if not name and original_url:
        path = urlparse(original_url).path.rstrip("/")
        base = os.path.basename(path)
        if base:
            name = safe_filename(unquote(base))
    if not name:
        name = "download"

    if not _has_extension(name):
        extension = content_type_extension(content_type) or sniff_extension(first_bytes)
        if extension:
            name += extension
    if _RESERVED.match(name.split(".", 1)[0]):
        name = "_" + name
    return safe_filename(name)


def _has_extension(name: str) -> bool:
    base = os.path.basename(name)
    return "." in base[1:] or base.lower().endswith((".tar.gz", ".tar.bz2", ".tar.xz"))


def split_extension(name: str) -> tuple[str, str]:
    """Split before multi-part extensions: ``a.tar.gz`` -> ('a', '.tar.gz')."""
    match = _KNOWN_EXT.search(name)
    if match:
        return name[:match.start()], match.group(1)
    root, ext = os.path.splitext(name)
    return root, ext


def unique_path(path: str, known_paths: set[str] | None = None) -> str:
    """Insert `` (1)``, `` (2)`` ... before the extension until the path is free."""
    known = known_paths or set()
    if not os.path.exists(path) and path not in known:
        return path
    root, ext = split_extension(path)
    i = 1
    while True:
        candidate = f"{root} ({i}){ext}"
        if not os.path.exists(candidate) and candidate not in known:
            return candidate
        i += 1


# MyDM used to write ``<download>.json`` metadata beside finished files.  The
# state now lives entirely in SQLite, so remove those leftovers on startup.
# Only exact MyDM sidecars are removed: a real download called ``notes.json``
# must never be mistaken for one.
_SIDECAR_KEYS = {"url", "final_url", "etag", "size"}


def cleanup_metadata_sidecars(directories) -> int:
    """Delete legacy MyDM ``*.json`` sidecars; return the number removed."""
    removed = 0
    seen: set[str] = set()
    for directory in directories:
        if not directory:
            continue
        try:
            root = os.path.normcase(os.path.abspath(directory))
        except (OSError, TypeError):
            continue
        if root in seen or not os.path.isdir(root):
            continue
        seen.add(root)
        for entry in os.listdir(root):
            if not entry.endswith(".json"):
                continue
            sidecar = os.path.join(root, entry)
            if not os.path.isfile(os.path.join(root, entry[:-5])):
                continue
            try:
                with open(sidecar, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if (not isinstance(data, dict) or set(data) != _SIDECAR_KEYS or
                        not isinstance(data["url"], str) or
                        not data["url"].startswith(("https://", "http://")) or
                        not isinstance(data["final_url"], str) or
                        not isinstance(data["etag"], str) or
                        not isinstance(data["size"], (int, float)) or
                        isinstance(data["size"], bool)):
                    continue
                os.remove(sidecar)
                removed += 1
            except (OSError, ValueError, UnicodeError):
                continue
    return removed


def format_size(n: float | int | None) -> str:
    if not n or n < 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    i = 0
    value = float(n)
    while value >= 1024 and i < len(units) - 1:
        value /= 1024
        i += 1
    return f"{value:.0f} {units[i]}" if i == 0 else f"{value:.2f} {units[i]}"


def format_speed(n: float) -> str:
    return format_size(n) + "/s"


def format_eta(seconds: float) -> str:
    """Human-readable estimate, e.g. ``3 min 27 sec``. Never a dash."""
    if seconds is None or seconds == float("inf") or seconds < 0:
        return "0 sec"
    seconds = int(seconds)
    if seconds <= 0:
        return "0 sec"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h} h")
    if m:
        parts.append(f"{m} min")
    if s or not parts:
        parts.append(f"{s} sec")
    return " ".join(parts)


def now() -> float:
    return time.time()


def normalize_headers(headers: dict | None) -> dict:
    out = {}
    for key, value in (headers or {}).items():
        if isinstance(key, str) and isinstance(value, (str, int, float)):
            out[key] = str(value)
    return out
