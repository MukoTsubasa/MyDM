"""Re-resolve an expired download link by revisiting the page it came from.

IDM remembers the web page a download was captured from. When the signed link
expires (403/410), it reloads that page and extracts a fresh URL for the same
video.  This module implements that behavior generically:

  * discover media URLs in JS player variables, <video>/<source>/<a> tags and
    raw JSON/HTML;
  * fingerprint links by the token hash embedded in the signed URL;
  * prefer the variant whose fingerprint matches the expired link, so the same
    quality is resumed instead of silently switching resolution.
"""

from __future__ import annotations

import base64
import html as html_module
import re
import urllib.parse
import urllib.request

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

MEDIA_HINT = re.compile(r"\.mp4|\.webm|\.mkv|\.m3u8|\.mpd|/get_file/|remote_control\.php", re.I)
JS_URL = re.compile(
    r"""(?P<key>video_alt_url2|video_alt_url|video_url|video_hd_url|download_url|file_url)"""
    r"""\s*[:=]\s*(['"])(?P<url>https?://.*?)\2""",
    re.I,
)
ATTR_URL = re.compile(
    r"""(?:src|href|data-video|data-url|data-file)\s*=\s*(['"])(https?://.*?)\1""", re.I,
)
BARE_URL = re.compile(r"https?://[^\s\"'<>\\)]+", re.I)

QUALITY_ORDER = {
    "video_url": 0,        # usually the default / 480p rendition
    "video_alt_url": 1,
    "video_alt_url2": 2,
    "video_hd_url": 3,
    "download_url": 4,
    "file_url": 5,
    "tag": 6,
    "bare": 7,
}


def _clean(value: str) -> str:
    value = html_module.unescape(value)
    value = value.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")
    value = value.rstrip("',);")
    return value


def estimate_stream_sizes(manifest_url: str, headers: dict | None = None) -> list[dict]:
    """Estimate variant sizes from playlists without downloading segments.

    Returns ``[{url, label, size, kind}]`` where kind is EXACT, AVERAGE or PEAK,
    mirroring XDM's StreamSize model.
    """
    import urllib.parse
    from .media import fetch_text

    text, final = fetch_text(manifest_url, headers)
    sizes: list[dict] = []

    if "<MPD" in text[:500] or final.lower().endswith(".mpd"):
        duration = 0.0
        for match in re.finditer(r'<Period[^>]*duration="PT([\d.]+)S"', text):
            duration += float(match.group(1))
        if not duration:
            for match in re.finditer(r'<SegmentTimeline.*?</SegmentTimeline>', text, re.S):
                duration += sum(int(m.group(1)) for m in
                                re.finditer(r'd="(\d+)"', match.group(0))) / 1000
        for match in re.finditer(r'<Representation\b([^>]*)>(.*?)</Representation>', text, re.S):
            attrs = dict(re.findall(r'(\w+)="([^"]*)"', match.group(1)))
            bandwidth = int(attrs.get("bandwidth") or 0)
            base = re.findall(r'<BaseURL>([^<]+)</BaseURL>', match.group(2))
            if not bandwidth or not base:
                continue
            sizes.append({"url": urllib.parse.urljoin(final, base[0].strip()),
                          "label": f"{attrs.get('height', '')}p".strip() or f"{bandwidth // 1000}k",
                          "size": int(bandwidth / 8 * duration) if duration else 0,
                          "kind": "PEAK" if duration else "UNKNOWN"})
        return sizes

    # HLS
    variants = []
    for match in re.finditer(r'#EXT-X-STREAM-INF:([^\n]+)\n([^\n#][^\n]*)', text):
        attrs = {key: value for key, _quote, value in
                 re.findall(r'([A-Z0-9-]+)=("?)([^",]+)\2', match.group(1))}
        variants.append((attrs, urllib.parse.urljoin(final, match.group(2).strip())))

    duration = 0.0
    exact = 0
    probe_url = variants[0][1] if variants else final
    if variants or "#EXTINF" in text:
        try:
            media, _ = fetch_text(probe_url, headers)
            duration = sum(float(m.group(1)) for m in
                           re.finditer(r'#EXTINF:([\d.]+)', media))
            for m in re.finditer(r'#EXT-X-BYTERANGE:(\d+)', media):
                exact += int(m.group(1))
        except Exception:
            pass

    if variants:
        for attrs, url in variants:
            bandwidth = int(attrs.get("AVERAGE-BANDWIDTH") or attrs.get("BANDWIDTH") or 0)
            res = attrs.get("RESOLUTION", "")
            label = f"{res.split('x')[-1]}p" if res else f"{bandwidth // 1000}k"
            if exact and len(variants) == 1:
                size, kind = exact, "EXACT"
            elif bandwidth and duration:
                size, kind = int(bandwidth / 8 * duration), (
                    "AVERAGE" if attrs.get("AVERAGE-BANDWIDTH") else "PEAK")
            else:
                size, kind = 0, "UNKNOWN"
            sizes.append({"url": url, "label": label, "size": size, "kind": kind})
    else:
        sizes.append({"url": final, "label": "media", "size": exact,
                      "kind": "EXACT" if exact else "UNKNOWN"})
    return sizes


def decode_token(url: str) -> str:
    """Return the leading identity hash from an ``acctoken`` query value."""
    try:
        token = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("acctoken", [""])[0]
        if not token:
            return ""
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        return raw.decode("utf-8", "replace").split("|", 1)[0]
    except Exception:
        return ""


def fingerprint(url: str) -> str:
    """Stable identity for a signed link, used to match it after refresh."""
    token_hash = decode_token(url)
    if token_hash:
        return token_hash
    path = urllib.parse.urlsplit(url).path
    stem = path.rsplit("/", 1)[-1]
    stem = re.sub(r"\.(mp4|webm|mkv|m3u8|mpd).*$", "", stem, flags=re.I)
    return stem


def discover_links(html: str, base_url: str) -> list[dict]:
    """Extract candidate media URLs, ordered by likely relevance."""
    found: dict[str, dict] = {}

    def add(url: str, source: str, trusted: bool = False) -> None:
        url = _clean(url)
        if not url.startswith(("http://", "https://")):
            return
        # Player variables are explicitly video URLs, so trust them even when
        # the URL has no recognisable media extension.
        if not trusted and not MEDIA_HINT.search(url):
            return
        found.setdefault(url, {"url": url, "source": source,
                               "quality": QUALITY_ORDER.get(source, 9)})

    for match in JS_URL.finditer(html):
        add(match.group("url"), match.group("key").lower(), trusted=True)
    for match in ATTR_URL.finditer(html):
        add(match.group(2), "tag")
    for match in BARE_URL.finditer(html):
        add(match.group(0), "bare")

    links = sorted(found.values(), key=lambda item: (item["quality"], item["url"]))
    return links


def fetch_page(page_url: str, headers: dict | None = None, timeout: int = 20) -> str:
    request = urllib.request.Request(
        page_url, headers={"User-Agent": DEFAULT_UA, "Accept": "text/html", **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(4 * 1024 * 1024).decode("utf-8", "replace")


def rank_links(links: list[dict], expected_fingerprint: str = "") -> list[dict]:
    """Put the variant matching the expired link first."""
    if not expected_fingerprint:
        return list(links)
    return sorted(
        links,
        key=lambda item: (
            0 if fingerprint(item["url"]) == expected_fingerprint else 1,
            item["quality"],
            item["url"],
        ),
    )
