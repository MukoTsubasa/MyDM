"""HLS / DASH manifest parsing and parallel segment download with ffmpeg remux.

Implements the optional media layer from blueprint section 4.4 Phase 4:

  * master playlists -> highest-bandwidth variant
  * media playlists -> .ts / .m4s segment URLs (relative URLs resolved)
  * MPEG-DASH -> best Representation, SegmentList / SegmentTemplate expansion
  * parallel segment fetch with retries, AES-128 decrypt when pycryptodome is
    installed, ordered concatenation and optional ffmpeg remux to MP4
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

MANIFEST_RE = re.compile(r"\.(m3u8|mpd)(\?|#|$)", re.I)


def is_manifest_url(url: str) -> bool:
    return bool(MANIFEST_RE.search(url or ""))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


# --------------------------------------------------------------------------- #
# fetching
# --------------------------------------------------------------------------- #
def fetch_text(url: str, headers: dict | None = None, timeout: int = 20) -> tuple[str, str]:
    request = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace"), response.geturl()


def fetch_bytes(url: str, headers: dict | None = None, timeout: int = 30) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


# --------------------------------------------------------------------------- #
# HLS
# --------------------------------------------------------------------------- #
def parse_m3u8(text: str, base_url: str) -> dict:
    """Return ``{type: 'master'|'media', variants|segments, keys, init}``."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    variants: list[dict] = []
    segments: list[str] = []
    keys: list[dict] = []
    init_segment: str | None = None
    media_sequence = 0
    pending_bandwidth = 0
    pending_resolution = ""

    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF:"):
            attrs = _attributes(line.split(":", 1)[1])
            pending_bandwidth = int(attrs.get("BANDWIDTH") or attrs.get("AVERAGE-BANDWIDTH") or 0)
            pending_resolution = attrs.get("RESOLUTION", "")
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            media_sequence = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-KEY:"):
            attrs = _attributes(line.split(":", 1)[1])
            if attrs.get("METHOD") == "AES-128" and attrs.get("URI"):
                keys.append({"uri": urllib.parse.urljoin(base_url, _unquote_attr(attrs["URI"])),
                             "iv": attrs.get("IV", "")})
        elif line.startswith("#EXT-X-MAP:"):
            attrs = _attributes(line.split(":", 1)[1])
            if attrs.get("URI"):
                init_segment = urllib.parse.urljoin(base_url, _unquote_attr(attrs["URI"]))
        elif line.startswith("#"):
            continue
        else:
            url = urllib.parse.urljoin(base_url, line)
            if pending_bandwidth or pending_resolution:
                variants.append({"url": url, "bandwidth": pending_bandwidth,
                                 "resolution": pending_resolution})
                pending_bandwidth, pending_resolution = 0, ""
            else:
                segments.append(url)

    if variants:
        variants.sort(key=lambda v: v["bandwidth"], reverse=True)
        return {"type": "master", "variants": variants}
    return {"type": "media", "segments": segments, "keys": keys,
            "init": init_segment, "media_sequence": media_sequence}


def _attributes(raw: str) -> dict:
    result = {}
    for match in re.finditer(r'([A-Z0-9\-]+)=("[^"]*"|[^,]*)', raw):
        result[match.group(1)] = match.group(2).strip().strip('"')
    return result


def _unquote_attr(value: str) -> str:
    return value.strip('"').replace("&amp;", "&")


# --------------------------------------------------------------------------- #
# DASH
# --------------------------------------------------------------------------- #
def parse_mpd(text: str, base_url: str) -> list[str]:
    """Return segment URLs for the highest-bandwidth Representation."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid MPD: {exc}") from exc

    representations = [el for el in root.iter() if _local(el.tag) == "Representation"]
    if not representations:
        raise ValueError("MPD contains no Representation")
    best = max(representations,
               key=lambda r: int(r.attrib.get("bandwidth") or r.attrib.get("bandwidth") or 0))
    # Resolve BaseURL (relative to the manifest) and then SegmentURL media
    # relative to that base.
    base = base_url
    bases = [node.text.strip() for node in best.iter()
             if _local(node.tag) == "BaseURL" and node.text]
    if not bases:
        bases = [node.text.strip() for node in root.iter()
                 if _local(node.tag) == "BaseURL" and node.text
                 and node not in best.iter()]
    for value in bases:
        base = urllib.parse.urljoin(base, value)

    segments = []
    for node in best.iter():
        if _local(node.tag) == "SegmentURL" and node.attrib.get("media"):
            segments.append(urllib.parse.urljoin(base, node.attrib["media"]))
    if not segments:
        for node in root.iter():
            if _local(node.tag) == "SegmentURL" and node.attrib.get("media"):
                segments.append(urllib.parse.urljoin(base, node.attrib["media"]))
    if not segments:
        segments = _expand_segment_template(best, root, base)
    if not segments:
        raise ValueError("could not resolve DASH segment URLs")
    return segments


def _expand_segment_template(representation, root, base_url: str) -> list[str]:
    template = None
    for node in list(representation.iter()) + list(root.iter()):
        if _local(node.tag) == "SegmentTemplate" and node.attrib.get("media"):
            template = node
            break
    if template is None:
        return []
    media = template.attrib["media"]
    timescale = int(template.get("timescale") or 1)
    duration = int(template.get("duration") or 0)
    start = int(template.get("startNumber") or 1)

    count = 0
    timeline = [n for n in template if _local(n.tag) == "SegmentTimeline"]
    if not timeline:
        timeline = [n for n in root.iter() if _local(n.tag) == "SegmentTimeline"]
    times = []
    if timeline:
        current = 0
        for entry in timeline[0]:
            if _local(entry.tag) != "S":
                continue
            current = int(entry.get("t", current))
            repeat = int(entry.get("r") or 0)
            if repeat < 0:
                raise ValueError("open-ended DASH SegmentTimeline is not supported")
            interval = int(entry.get("d") or 0)
            if interval <= 0:
                raise ValueError("DASH SegmentTimeline entry has no duration")
            for _ in range(repeat + 1):
                times.append(current)
                current += interval
        count = len(times)
    if not count and duration:
        period = [n for n in root.iter() if _local(n.tag) == "Period"]
        span = 0
        if period:
            span = float(period[0].attrib.get("duration") or 0)
        if not span:
            for node in root.iter():
                if _local(node.tag) in ("S", "SegmentTimeline"):
                    span += duration / timescale
        count = max(1, int(span * timescale / duration)) if duration else 0

    urls = []
    for number in range(start, start + count):
        rendered = (media.replace("$Number$", str(number))
                    .replace("$Bandwidth$", representation.attrib.get("bandwidth", ""))
                    .replace("$RepresentationID$", representation.attrib.get("id", ""))
                    .replace("$Time$", str(times[number - start] if times else 0)))
        rendered = re.sub(r"\$Number%0\d+d\$", lambda m: format(number, m.group(0)[8:-1]), rendered)
        urls.append(urllib.parse.urljoin(base_url, rendered))
    return urls


# --------------------------------------------------------------------------- #
# download + assembly
# --------------------------------------------------------------------------- #
def download_media(
    url: str,
    dest_dir: str,
    headers: dict | None = None,
    threads: int = 8,
    *,
    task=None,
    ffmpeg: str | None = None,
    temp_dir: str | None = None,
) -> dict:
    """Download a manifest stream; return ``{path, filename, size, kind}``."""
    text, final_url = fetch_text(url, headers)
    headers = headers or {}
    if final_url.lower().endswith(".mpd") or text.lstrip().startswith("<?xml") or "<MPD" in text[:400]:
        kind = "dash"
        segments = parse_mpd(text, final_url)
        init_segment = None
        keys: list[dict] = []
        media_sequence = 0
    else:
        kind = "hls"
        playlist = parse_m3u8(text, final_url)
        if playlist["type"] == "master":
            chosen = playlist["variants"][0]["url"]
            text, final_url = fetch_text(chosen, headers)
            playlist = parse_m3u8(text, final_url)
        segments = playlist["segments"]
        init_segment = playlist["init"]
        keys = playlist["keys"]
        media_sequence = playlist["media_sequence"]

    # yt-dlp-style DRM refusal: never attempt to bypass Widevine/PlayReady/FairPlay.
    drm_patterns = (
        r'skd://', r'com\.apple\.streamingkeydelivery',
        r'com\.microsoft\.playready', r'urn:uuid:edef8ba9',
        r'#EXT-X-KEY:METHOD=(?!NONE|AES-128)',
    )
    if any(re.search(pattern, text, re.I) for pattern in drm_patterns):
        raise ValueError("This stream is DRM-protected and cannot be downloaded.")

    if not segments:
        raise ValueError("manifest contains no media segments")
    if keys:
        _assert_decryptor()

    os.makedirs(dest_dir, exist_ok=True)
    if temp_dir:
        os.makedirs(temp_dir, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="mydm-media-", dir=temp_dir or dest_dir)
    counter = {"done": 0}
    counter_lock = threading.Lock()

    def grab(index: int, segment_url: str) -> str:
        target = os.path.join(workdir, f"seg_{index:06d}")
        last_error = None
        for attempt in range(3):
            if task and not task._wait_running():
                raise InterruptedError("media download canceled")
            try:
                data = fetch_bytes(segment_url, headers)
                if task and not task._wait_running():
                    raise InterruptedError("media download canceled")
                if keys:
                    data = _decrypt(data, keys[-1], segment_url, headers,
                                    media_sequence + index)
                with open(target, "wb") as fh:
                    fh.write(data)
                with counter_lock:
                    counter["done"] += 1
                    if task:
                        task.set_media_progress(counter["done"], len(segments) + bool(init_segment))
                return target
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if isinstance(exc, InterruptedError):
                    raise
        raise IOError(f"segment {index} failed: {last_error}")

    paths: list[str | None] = [None] * len(segments)
    failures: list[int] = []
    with ThreadPoolExecutor(max_workers=max(1, threads)) as pool:
        futures = {pool.submit(grab, i, segment_url): i
                   for i, segment_url in enumerate(segments)}
        for future in as_completed(futures):
            index = futures[future]
            try:
                paths[index] = future.result()
            except Exception as exc:  # noqa: BLE001
                failures.append(index)
                print(f"media segment {index} failed: {exc}")
    if task and not task._wait_running():
        shutil.rmtree(workdir, ignore_errors=True)
        raise InterruptedError("media download canceled")
    if failures and not os.environ.get('MYDM_SKIP_UNAVAILABLE'):
        shutil.rmtree(workdir, ignore_errors=True)
        raise IOError(f"{len(failures)} media segment(s) failed: {failures[:8]}")

    base_name = os.path.basename(urllib.parse.urlparse(final_url).path) or "stream"
    container = ".mp4" if kind == "dash" or (init_segment and "m4s" in segments[0]) else ".ts"
    stem = os.path.splitext(base_name)[0] or "stream"
    merged = os.path.join(dest_dir, stem + container)
    with open(merged, "wb") as out:
        if init_segment:
            out.write(fetch_bytes(init_segment, headers))
        for path in paths:
            if path:
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, out)

    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if ffmpeg and container == ".ts":
        mp4 = os.path.join(dest_dir, stem + ".mp4")
        try:
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", merged,
                            "-c", "copy", "-bsf:a", "aac_adtstoasc", mp4],
                           check=True, timeout=600)
            os.remove(merged)
            merged = mp4
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            pass  # keep the .ts file if remuxing is unavailable

    shutil.rmtree(workdir, ignore_errors=True)
    return {
        "path": merged, "filename": os.path.basename(merged),
        "size": os.path.getsize(merged), "kind": kind,
    }


def _assert_decryptor() -> None:
    try:
        from Crypto.Cipher import AES  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "This HLS stream is AES-128 encrypted. Install pycryptodome "
            "(pip install pycryptodome) to decrypt it. Optional MYDM_HLS_KEY "
            "and MYDM_HLS_IV overrides also require pycryptodome."
        ) from exc


def _decrypt(data: bytes, key_info: dict, segment_url: str, headers: dict,
             sequence: int) -> bytes:
    import os

    from Crypto.Cipher import AES

    external_key = os.environ.get('MYDM_HLS_KEY')
    if external_key:
        key = bytes.fromhex(external_key.replace('0x', ''))
    else:
        key = fetch_bytes(key_info["uri"], headers)
    external_iv = os.environ.get('MYDM_HLS_IV')
    if key_info.get("iv") or external_iv:
        iv = bytes.fromhex((external_iv or key_info["iv"]).replace("0x", ""))
    else:
        # The IV follows the playlist's media sequence, not the URL filename.
        iv = sequence.to_bytes(16, "big")
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return cipher.decrypt(data)
