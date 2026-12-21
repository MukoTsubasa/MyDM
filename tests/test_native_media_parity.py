"""Executable, standalone manifest planner tests; no native GUI or network needed."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]

CPP = r'''
#include "media_parity.h"
#include <cassert>
#include <iostream>
using namespace media_parity;

template <typename Fn>
void rejects(Fn fn, const std::string& match) {
    try { fn(); }
    catch (const Error& error) {
        assert(std::string(error.what()).find(match) != std::string::npos);
        return;
    }
    assert(false && "expected an explicit planner error");
}
int main() {
    const std::string base = "https://cdn.example/x/master.m3u8?token=old";
    assert(resolve_url(base, "../v/media.m3u8?sig=1") ==
           "https://cdn.example/v/media.m3u8?sig=1");
    assert(resolve_url(base, "?token=new") ==
           "https://cdn.example/x/master.m3u8?token=new");
    assert(resolve_url(base, "//other.example/a") == "https://other.example/a");
    // A child with no query of its own inherits the manifest query only while
    // it stays on the manifest origin; its own query or another origin wins.
    assert(resolve_url(base, "seg.ts") ==
           "https://cdn.example/x/seg.ts?token=old");
    assert(resolve_url(base, "seg.ts?own=1") ==
           "https://cdn.example/x/seg.ts?own=1");
    assert(resolve_url(base, "https://other.example/seg.ts") ==
           "https://other.example/seg.ts");
    assert(resolve_url(base, "//other.example/seg.ts") ==
           "https://other.example/seg.ts");
    // A segment requested from its start needs no Range header (some CDNs
    // reject any Range on segments); a non-zero offset still does.
    assert(!range_needed(Resource{"https://cdn.example/s.ts", {0, 5, true}}));
    assert(range_needed(Resource{"https://cdn.example/s.ts", {5, 5, true}}));
    assert(!range_needed(Resource{"https://cdn.example/s.ts", {0, 0, false}}));
    rejects([&]{ resolve_url(base, "file:///bad"); }, "scheme");
    rejects([&]{ resolve_url(base, "https://evil.example@cdn.example/a"); }, "authority");
    rejects([&]{ resolve_url(base, std::string("x\0.ts", 5)); }, "control");

    auto master = parse_hls(
        "#EXTM3U\n#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=12,RESOLUTION=1920x1080\n"
        "  hi.m3u8?x=1  \n#EXT-X-STREAM-INF:BANDWIDTH=4\nlo.m3u8\n", base);
    assert(master.master && master.variants.size() == 2);
    assert(select_variant(master).url == "https://cdn.example/x/hi.m3u8?x=1");
    assert(select_variant(master).bandwidth == 12);
    // Max-resolution cap: highest variant at/below the cap, default unchanged.
    assert(variant_height("1920x1080") == 1080);
    assert(variant_height("1920X720") == 720);
    assert(variant_height("") == 0 && variant_height("garbage") == 0);
    auto capped = parse_hls(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900,RESOLUTION=1920x1080\nhi.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=500,RESOLUTION=1280x720\nmid.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=200,RESOLUTION=640x360\nlo.m3u8\n", base);
    assert(select_variant(capped).bandwidth == 900);           // no cap
    assert(select_variant(capped, 720).bandwidth == 500);      // at/below cap
    assert(select_variant(capped, 1080).bandwidth == 900);
    assert(select_variant(capped, 100).bandwidth == 200);      // nothing fits: lowest
    auto live = parse_hls(
        "#EXTM3U\r\n#EXT-X-MEDIA-SEQUENCE:87\r\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"keys/a&amp;b\",IV=0x2\r\n"
        "#EXT-X-MAP:URI=\"init.mp4\",BYTERANGE=\"4@2\"\r\n"
        "#EXT-X-BYTERANGE:5@9\r\n"
        "file.m4s\r\n#EXT-X-BYTERANGE:3\r\nfile.m4s\r\n"
        "#EXT-X-KEY:METHOD=NONE\r\n"
        "#EXT-X-MAP:URI=\"init2.mp4\"\r\n"
        "clear.m4s\r\n", base);
    assert(!live.master && !live.end_list && live.media_sequence == 87);
    assert(live.segments.size() == 3);
    assert(live.segments[0].key.uri ==
           "https://cdn.example/x/keys/a&b?token=old");
    assert(live.segments[0].sequence == 87 && iv_for(live.segments[0])[15] == 2);
    assert(live.segments[1].sequence == 88);
    assert(live.segments[1].media.range.offset == 14);
    assert(range_header(live.segments[1].media) == "bytes=14-16");
    assert(live.segments[1].init->range.offset == 2);
    assert(range_header(*live.segments[1].init) == "bytes=2-5");
    assert(live.segments[1].init_key.uri == live.segments[1].key.uri);
    assert(live.segments[2].key.uri.empty() && live.segments[2].init_key.uri.empty());
    auto order = assembly_order(live.segments);
    assert(order.size() == 5 && order[0].initialization &&
           !order[1].initialization && !order[2].initialization &&
           order[3].initialization && !order[4].initialization);
    assert(order[3].resource.url == "https://cdn.example/x/init2.mp4?token=old");
    assert(iv_for(order[0])[15] == 2);
    assert(valid_range_response(live.segments[1].media, 206, "bytes 14-16/50", 3));
    assert(!valid_range_response(live.segments[1].media, 200, "", 3));
    assert(!valid_range_response(live.segments[1].media, 206, "bytes 0-2/50", 3));
    assert(!valid_range_response(live.segments[1].media, 206, "bytes 14-16/50", 4));
    assert(parse_hls("#EXTM3U\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n", base).end_list);
    auto planned = plan_manifest(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=11\nvariant.m3u8\n", base,
        [&](const std::string& requested) {
            assert(requested ==
                   "https://cdn.example/x/variant.m3u8?token=old");
            return std::pair<std::string, std::string>{
                "#EXTM3U\n#EXTINF:2,\npart.ts\n",
                "https://redirect.example/final/list.m3u8"};
        });
    assert(planned.kind == "hls" && planned.live_snapshot);
    assert(planned.segments[0].media.url == "https://redirect.example/final/part.ts");
    assert(planned.source_url == "https://redirect.example/final/list.m3u8");
    rejects([&] {
        plan_manifest("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nloop.m3u8\n",
                      base, [&](const std::string&) {
                          return std::pair<std::string, std::string>{
                              "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nloop.m3u8\n",
                              base};
                      });
    }, "nesting");
    auto key_rotation = parse_hls(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:65536\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"first.key\"\na.ts\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"second.key\",IV=0xF\nb.ts\n"
        "#EXT-X-KEY:METHOD=NONE\nc.ts\n", base);
    assert(key_rotation.segments[0].key.uri != key_rotation.segments[1].key.uri);
    assert(iv_for(key_rotation.segments[0])[13] == 1);
    assert(iv_for(key_rotation.segments[1])[15] == 15);
    assert(key_rotation.segments[2].key.uri.empty());
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-BYTERANGE:3\nx.ts\n", base); },
            "predecessor");
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://key\"\nx.ts\n", base); },
            "DRM");
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"key\"\n"
                            "#EXT-X-MAP:URI=\"init\"\nx.m4s\n", base); }, "explicit IV");
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-PART:URI=\"x\"\na.ts\n", base); },
            "partial");
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\","
                            "URI=\"audio.m3u8\"\n#EXT-X-STREAM-INF:BANDWIDTH=10,"
                            "AUDIO=\"a\"\nvideo.m3u8\n", base); }, "A/V muxing");
    assert(parse_hls("#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,"
                     "URI=\"key?a=1&b=2\"\na.ts\n", base).segments[0].key.uri ==
           "https://cdn.example/x/key?a=1&b=2");
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-BYTERANGE:3@0\none.ts\n"
                            "#EXT-X-BYTERANGE:4\ntwo.ts\n", base); }, "predecessor");
    rejects([&]{ parse_hls(std::string(max_manifest_bytes + 1, 'a'), base); },
            "limit");
    rejects([&]{ parse_hls("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2\n", base); },
            "incomplete");

    const std::string mpd =
        "<?xml version=\"1.0\"?>"
        "<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\">"
        "<BaseURL>assets/</BaseURL><Period duration=\"PT2.5S\">"
        "<AdaptationSet><BaseURL>video/</BaseURL>"
        "<SegmentTemplate timescale=\"1000\" startNumber=\"8\" "
        "media=\"$RepresentationID$/$Number%03d$-$Time$.m4s\" "
        "initialization=\"$RepresentationID$/init.mp4\">"
        "<SegmentTimeline><S t=\"100\" d=\"1000\" r=\"1\"/>"
        "<S t=\"5000\" d=\"500\"/></SegmentTimeline></SegmentTemplate>"
        "<Representation id=\"low\" bandwidth=\"90\"/>"
        "<Representation id=\"high\" bandwidth=\"180\"/>"
        "</AdaptationSet></Period></MPD>";
    auto dash = parse_dash(mpd, "https://cdn.example/live/manifest.mpd");
    assert(dash.representation_id == "high" && dash.bandwidth == 180);
    assert(dash.segments.size() == 3);
    assert(dash.segments[0].media.url ==
           "https://cdn.example/live/assets/video/high/008-100.m4s");
    assert(dash.segments[1].media.url ==
           "https://cdn.example/live/assets/video/high/009-1100.m4s");
    assert(dash.segments[2].media.url ==
           "https://cdn.example/live/assets/video/high/010-5000.m4s");
    assert(dash.segments[0].init->url ==
           "https://cdn.example/live/assets/video/high/init.mp4");
    assert(plan_manifest(mpd, "https://cdn.example/live/manifest.mpd",
           [&](const std::string&) -> std::pair<std::string, std::string> {
               assert(false && "DASH does not fetch a variant");
               return {};
           }).kind == "dash");
    auto list = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"10\">"
        "<SegmentList><Initialization sourceURL=\"shared.mp4\" range=\"0-9\"/>"
        "<SegmentURL media=\"shared.mp4\" mediaRange=\"10-19\"/>"
        "<SegmentURL media=\"shared.mp4\" mediaRange=\"20-29\"/>"
        "</SegmentList></Representation></AdaptationSet></Period></MPD>", base);
    assert(list.segments.size() == 2 && list.segments[0].init->range.length == 10);
    assert(range_header(list.segments[1].media) == "bytes=20-29");
    auto inherited = parse_dash(
        "<MPD><Period><AdaptationSet>"
        "<SegmentList><Initialization sourceURL=\"init.mp4\"/></SegmentList>"
        "<Representation id=\"v\" bandwidth=\"1\"><SegmentList>"
        "<SegmentURL media=\"one.m4s\"/></SegmentList></Representation>"
        "</AdaptationSet></Period></MPD>", base);
    assert(inherited.segments[0].init->url ==
           "https://cdn.example/x/init.mp4?token=old");
    auto duration = parse_dash(
        "<MPD mediaPresentationDuration=\"PT2.1S\"><Period><AdaptationSet>"
        "<Representation id=\"v\" bandwidth=\"12\"><SegmentTemplate "
        "timescale=\"10\" duration=\"10\" media=\"s-$Number$.m4s\"/>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(duration.segments.size() == 3);
    rejects([&]{ parse_dash("<!DOCTYPE MPD><MPD/>", base); }, "DTD");
    rejects([&]{ parse_dash("<MPD type=\"dynamic\"><Period/></MPD>", base); }, "dynamic");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet><Representation>"
                            "<ContentProtection/></Representation></AdaptationSet>"
                            "</Period></MPD>", base); }, "DRM");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet><Representation>"
                            "<SegmentTemplate media=\"x-$Time$\">"
                            "<SegmentTimeline><S d=\"1\" r=\"-1\"/></SegmentTimeline>"
                            "</SegmentTemplate></Representation></AdaptationSet>"
                            "</Period></MPD>", base); }, "open-ended");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet><Representation>"
                            "<SegmentBase/></Representation></AdaptationSet>"
                            "</Period></MPD>", base); }, "SegmentBase");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet>"
                            "<Representation id=\"v\"/></AdaptationSet>"
                            "<AdaptationSet><Representation id=\"a\"/></AdaptationSet>"
                            "</Period></MPD>", base); }, "A/V muxing");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet><Representation>"
                            "<SegmentTemplate media=\"x\" duration=\"1\"/>"
                            "</Representation></AdaptationSet></Period></MPD>", base); },
            "bounded");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet><Representation>"
                            "<SegmentTemplate media=\"x-$Number$\" duration=\"1\" "
                            "initialization=\"init-$Time$\"/>"
                            "</Representation></AdaptationSet></Period></MPD>",
                            base); }, "bounded");
    rejects([&]{ parse_dash("<MPD mediaPresentationDuration=\"PT1S\">"
                            "<Period><AdaptationSet><Representation>"
                            "<SegmentTemplate media=\"x-$Number$\" duration=\"1\" "
                            "initialization=\"init-$Time$\"/>"
                            "</Representation></AdaptationSet></Period></MPD>",
                            base); }, "per-segment");
    rejects([&]{ parse_dash("<MPD><Period><AdaptationSet><Representation>"
                            "<SegmentTemplate media=\"x-$Number$\">"
                            "<SegmentTimeline><S d=\"1\" r=\"10000\"/>"
                            "</SegmentTimeline></SegmentTemplate></Representation>"
                            "</AdaptationSet></Period></MPD>", base); }, "limit");
    // Multi-Period: the longest Period wins (a short ad Period must not).
    auto multi = parse_dash(
        "<MPD mediaPresentationDuration=\"PT12S\">"
        "<Period duration=\"PT2S\"><AdaptationSet><Representation id=\"short\" "
        "bandwidth=\"5\"><SegmentTemplate timescale=\"1\" duration=\"1\" "
        "media=\"s-$Number$.m4s\"/></Representation></AdaptationSet></Period>"
        "<Period duration=\"PT10S\"><AdaptationSet><Representation id=\"long\" "
        "bandwidth=\"9\"><SegmentTemplate timescale=\"1\" duration=\"1\" "
        "media=\"l-$Number$.m4s\"/></Representation></AdaptationSet></Period></MPD>",
        base);
    assert(multi.representation_id == "long" && multi.segments.size() == 10);
    // Max-resolution cap for DASH representations (height on Representation).
    const std::string mixed =
        "<MPD><Period><AdaptationSet>"
        "<Representation id=\"uhd\" bandwidth=\"900\" height=\"2160\">"
        "<SegmentList><SegmentURL media=\"a.m4s\"/></SegmentList></Representation>"
        "<Representation id=\"hd\" bandwidth=\"500\" height=\"720\">"
        "<SegmentList><SegmentURL media=\"b.m4s\"/></SegmentList></Representation>"
        "</AdaptationSet></Period></MPD>";
    assert(parse_dash(mixed, base).representation_id == "uhd");
    assert(parse_dash(mixed, base, 1080).representation_id == "hd");
    assert(parse_dash(mixed, base, 100).representation_id == "uhd"); // nothing fits
    // Without durations the first Period is the deterministic fallback.
    auto multi_no_span = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"first\" "
        "bandwidth=\"1\"><SegmentList><SegmentURL media=\"1.m4s\"/></SegmentList>"
        "</Representation></AdaptationSet></Period>"
        "<Period><AdaptationSet><Representation id=\"second\" "
        "bandwidth=\"2\"><SegmentList><SegmentURL media=\"2.m4s\"/></SegmentList>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(multi_no_span.representation_id == "first");
    std::cout << "media_parity fixture checks passed\n";
}
'''


class MediaParityTests(unittest.TestCase):
    def test_header_with_zig(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig c++ is not available")
        with tempfile.TemporaryDirectory(prefix="mydm-media-parity-") as tmp:
            src = pathlib.Path(tmp, "test.cpp")
            exe = pathlib.Path(tmp, "test.exe")
            src.write_text(CPP, encoding="utf-8")
            compiled = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-Wall", "-Wextra", "-Werror",
                 "-I", str(ROOT / "native"),
                 str(src), "-o", str(exe)],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [str(exe)], capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("fixture checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
