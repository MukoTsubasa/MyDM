"""Tests for the blueprint-driven features: limiter, categories, media, splitting."""

import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from core import CategoryRouter, DownloadTask, RateLimiter, Segment, TokenBucket
from core.media import parse_m3u8, parse_mpd
from core.utils import unique_path


class FeatureTests(unittest.TestCase):
    def test_token_bucket_throttles(self):
        bucket = TokenBucket(1000)
        start = time.monotonic()
        for _ in range(3):
            bucket.acquire(500)
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.4)

    def test_rate_limiter_global_and_job(self):
        limiter = RateLimiter(2000)
        limiter.set_job("job1", 1000)
        start = time.monotonic()
        limiter.acquire("job1", 1000)
        limiter.acquire("job1", 1000)
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.4)

    def test_categories(self):
        router = CategoryRouter(r"C:\Downloads")
        name, folder = router.route("song.mp3", "https://music.example.com/a", "audio/mpeg")
        self.assertEqual(name, "Music")
        self.assertTrue(folder.endswith("Music"))
        name, folder = router.route("archive.tar.gz", "https://x.test/a", "application/gzip")
        self.assertEqual(name, "Archives")
        name, folder = router.route("unknown.xyz", "https://x.test/a", "application/octet-stream")
        self.assertEqual(name, "General")
        self.assertIsNone(folder)

    def test_unique_path_multipart_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "archive.tar.gz")
            open(path, "wb").close()
            result = unique_path(path)
            self.assertEqual(os.path.basename(result), "archive (1).tar.gz")

    def test_m3u8_master_and_media(self):
        master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360
low/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1920x1080
high/playlist.m3u8
"""
        parsed = parse_m3u8(master, "https://cdn.test/v/master.m3u8")
        self.assertEqual(parsed["type"], "master")
        self.assertEqual(parsed["variants"][0]["bandwidth"], 2500000)
        self.assertEqual(parsed["variants"][0]["url"],
                         "https://cdn.test/v/high/playlist.m3u8")

        media = """#EXTM3U
#EXT-X-KEY:METHOD=AES-128,URI="key.bin"
#EXTINF:10,
seg0.ts
#EXTINF:10,
/absolute/seg1.ts
"""
        parsed = parse_m3u8(media, "https://cdn.test/v/playlist.m3u8")
        self.assertEqual(parsed["type"], "media")
        self.assertEqual(parsed["segments"],
                         ["https://cdn.test/v/seg0.ts", "https://cdn.test/absolute/seg1.ts"])
        self.assertEqual(parsed["keys"][0]["uri"], "https://cdn.test/v/key.bin")

    def test_playlist_size_estimation(self):
        from core.linkrefresh import estimate_stream_sizes
        master = ("#EXTM3U\n"
                  "#EXT-X-STREAM-INF:BANDWIDTH=1600000,AVERAGE-BANDWIDTH=800000,"
                  "RESOLUTION=1280x720\n720.m3u8\n")
        media = "#EXTM3U\n#EXTINF:5,\na.ts\n#EXTINF:5,\nb.ts\n"
        with patch("core.media.fetch_text",
                   side_effect=[(master, "https://test/master.m3u8"),
                                (media, "https://test/720.m3u8")]):
            sizes = estimate_stream_sizes("https://test/master.m3u8")
        self.assertEqual(sizes[0]["url"], "https://test/720.m3u8")
        self.assertEqual(sizes[0]["label"], "720p")
        self.assertEqual(sizes[0]["kind"], "AVERAGE")
        self.assertEqual(sizes[0]["size"], 1_000_000)

    def test_mpd_segment_list(self):
        mpd = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">
 <Period duration="PT4S">
  <AdaptationSet>
   <Representation bandwidth="1000000" mimeType="video/mp4">
    <BaseURL>video/</BaseURL>
    <SegmentList>
      <SegmentURL media="1.m4s"/><SegmentURL media="2.m4s"/>
    </SegmentList>
   </Representation>
  </AdaptationSet>
 </Period>
</MPD>"""
        segments = parse_mpd(mpd, "https://dash.test/manifest.mpd")
        self.assertEqual(segments, ["https://dash.test/video/1.m4s",
                                    "https://dash.test/video/2.m4s"])

    def test_dynamic_midpoint_split(self):
        task = DownloadTask("https://example.test/big.bin", tempfile.gettempdir(),
                            threads=4)
        task.support_range = True
        task.segments = [Segment(0, 0, 8_000_000, current=0, status="active")]
        task._active_count = 1
        remainder = task._split_largest()
        self.assertIsNotNone(remainder)
        self.assertEqual(task.segments[0].end, remainder.start - 1)
        self.assertGreaterEqual(remainder.remaining, 1_000_000)
        self.assertEqual(len(task.segments), 2)

    def test_referer_derivation(self):
        cases = {
            "https://vcdn.porndd.com/remote_control.php?file=x": "https://porndd.com/",
            "https://cdn.example.co.uk/video/a.mp4": "https://example.co.uk/",
            "https://example.com/a.mp4": None,
            "https://127.0.0.1:8000/a.mp4": None,
        }
        for url, expected in cases.items():
            task = DownloadTask(url, tempfile.gettempdir())
            task._ensure_referer()
            self.assertEqual(task.headers.get("Referer"), expected, url)
        explicit = DownloadTask("https://vcdn.porndd.com/a.mp4", tempfile.gettempdir(),
                                headers={"Referer": "https://page.test/"})
        explicit._ensure_referer()
        self.assertEqual(explicit.headers["Referer"], "https://page.test/")

    def test_magic_byte_sniffing(self):
        from core.utils import sniff_extension
        self.assertEqual(sniff_extension(b"%PDF-1.7..."), ".pdf")
        self.assertEqual(sniff_extension(b"\x00\x00\x00\x18ftypisom"), ".mp4")
        self.assertEqual(sniff_extension(b"PK\x03\x04xxx"), ".zip")
        self.assertEqual(sniff_extension(b"no clue"), "")

    def test_refusal_classification(self):
        from core import DownloadTask, Segment
        task = DownloadTask('https://example.test/a.bin', tempfile.gettempdir())
        task.segments = [Segment(0, 0, 1000, status='active')]
        task._last_data_at = time.time()
        self.assertEqual(task._classify_refusal(), 'busy')
        task._last_data_at = 0
        task.segments[0].status = 'pending'
        self.assertEqual(task._classify_refusal(), 'expired')

    def test_backoff_jitter_bounds(self):
        from core import DownloadTask
        for attempt in range(6):
            delay = DownloadTask._backoff_delay(attempt)
            self.assertGreaterEqual(delay, 0)
            self.assertLessEqual(delay, 30.0)

    def test_refresh_url_keeps_state(self):
        task = DownloadTask("https://old.test/file", tempfile.gettempdir())
        task.segments = [Segment(0, 0, 1000, current=400, downloaded=400)]
        task.refresh_url("https://new-signed.test/file", {"Cookie": "token=abc"})
        self.assertEqual(task.url, "https://new-signed.test/file")
        self.assertEqual(task.segments[0].downloaded, 400)
        self.assertEqual(task.headers["Cookie"], "token=abc")


if __name__ == "__main__":
    unittest.main()
