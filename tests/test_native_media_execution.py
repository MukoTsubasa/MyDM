"""Executable assembly-plan tests for media_parity.h; no GUI or network needed.

Covers the execution layer built on top of the manifest planner:
per-segment key rotation, live-snapshot reload descriptors/dedupe,
implicit byte ranges, init/map ordering (HLS + DASH), and fail-closed
DRM/dynamic rejection.
"""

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
#include <optional>
#include <utility>
#include <vector>
using namespace media_parity;

template <typename Fn>
void rejects(Fn fn, const std::string& match) {
    try { fn(); }
    catch (const Error& error) {
        assert(std::string(error.what()).find(match) != std::string::npos);
        return;
    }
    std::cerr << "expected planner error containing: " << match << "\n";
    assert(false && "expected an explicit planner error");
}
static auto no_fetch = [](const std::string&) -> std::pair<std::string, std::string> {
    assert(false && "no variant fetch expected");
    return {};
};
static bool ends(const std::string& s, const std::string& suffix) {
    // A manifest query may be inherited by a child URL; compare the path.
    const std::string path = s.substr(0, s.find('?'));
    return path.size() >= suffix.size() &&
           path.substr(path.size() - suffix.size()) == suffix;
}

int main() {
    const std::string base = "https://cdn.example/x/master.m3u8?token=old";

    // ---- Per-segment key rotation preserved into executable fetches ----
    auto rotated = build_assembly_plan(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:100\n#EXT-X-TARGETDURATION:6\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"k1.key\",IV=0x1\n"
        "#EXT-X-MAP:URI=\"init1.mp4\"\na.m4s\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"k2.key\"\nb.m4s\n"
        "#EXT-X-KEY:METHOD=NONE\n#EXT-X-MAP:URI=\"init2.mp4\"\nc.m4s\n"
        "#EXT-X-ENDLIST\n", base, no_fetch);
    assert(rotated.kind == "hls" && rotated.complete && !rotated.live_snapshot);
    assert(rotated.segments.size() == 3);
    // Segments themselves carry their own key (not one global key).
    assert(ends(rotated.segments[0].key.uri, "/k1.key"));
    assert(ends(rotated.segments[1].key.uri, "/k2.key"));
    assert(rotated.segments[2].key.uri.empty());
    assert(rotated.segments[0].init_key.uri == rotated.segments[0].key.uri);
    // Fetches: init1, a(k1), b(k2), init2(clear), c(clear) -- in order.
    assert(rotated.fetches.size() == 5);
    assert(rotated.fetches[0].initialization && ends(rotated.fetches[0].resource.url, "/init1.mp4"));
    assert(rotated.fetches[0].encrypted() && rotated.fetches[0].iv[15] == 1);
    assert(!rotated.fetches[1].initialization && ends(rotated.fetches[1].resource.url, "/a.m4s"));
    assert(ends(rotated.fetches[1].key.uri, "/k1.key") && rotated.fetches[1].iv[15] == 1);
    assert(ends(rotated.fetches[2].key.uri, "/k2.key"));
    // k2 has no explicit IV: derived from media sequence 101, not reused k1 IV.
    assert(rotated.fetches[2].sequence == 101 && rotated.fetches[2].iv[15] == 101);
    assert(rotated.fetches[2].iv != rotated.fetches[1].iv);
    assert(rotated.fetches[3].initialization && ends(rotated.fetches[3].resource.url, "/init2.mp4"));
    assert(!rotated.fetches[3].encrypted() && !rotated.fetches[4].encrypted());
    assert(ends(rotated.fetches[4].resource.url, "/c.m4s"));

    // Sequence-derived IV follows media sequence across a rotation boundary.
    auto derived = build_assembly_plan(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:65536\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"first.key\"\na.ts\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"second.key\",IV=0xF\nb.ts\n"
        "#EXT-X-ENDLIST\n", base, no_fetch);
    assert(derived.fetches.size() == 2);
    assert(derived.fetches[0].iv[13] == 1 && derived.fetches[0].iv[15] == 0);
    assert(derived.fetches[1].iv[15] == 15);

    // ---- Live snapshot: not complete, explicit reload descriptor ----
    auto live = build_assembly_plan(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=11\nvariant.m3u8\n", base,
        [](const std::string&) {
            return std::pair<std::string, std::string>{
                "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:10\n#EXT-X-TARGETDURATION:6\n"
                "#EXTINF:6,\ns10.ts\n#EXTINF:6,\ns11.ts\n",
                "https://redirect.example/final/list.m3u8"};
        });
    assert(live.live_snapshot && !live.complete && !live.end_list);
    assert(live.live.live_snapshot && !live.live.end_list);
    assert(live.live.playlist_url == "https://redirect.example/final/list.m3u8");
    assert(live.live.reload_url == live.live.playlist_url);
    assert(live.live.media_sequence == 10);
    assert(live.live.first_sequence == 10 && live.live.last_sequence == 11);
    assert(live.live.next_sequence == 12);
    assert(live.live.has_target_duration && live.live.target_duration == 6);
    assert(live.live.has_segments && live.fetches.size() == 2);

    // End-list (VOD) snapshot is complete and carries no reload target.
    auto vod = build_assembly_plan(
        "#EXTM3U\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n", base, no_fetch);
    assert(vod.complete && vod.end_list && !vod.live_snapshot);
    assert(vod.live.reload_url.empty() && vod.live.playlist_url == base);

    // Live reload dedupe + sliding-window gap detection.
    auto fresh = parse_hls(
        "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:10\ns10.ts\ns11.ts\ns12.ts\n", base).segments;
    assert(new_live_segments(fresh, std::nullopt).size() == 3);
    auto only_new = new_live_segments(fresh, 11);
    assert(only_new.size() == 1 && only_new[0].sequence == 12);
    assert(new_live_segments(fresh, 12).empty());
    assert(new_live_segments(fresh, 9).size() == 3); // contiguous from 10
    rejects([&] { new_live_segments(fresh, 5); }, "gap");

    // Hand-built plan claiming complete+live_snapshot fails closed.
    rejects([&] {
        ManifestPlan bogus{"hls", base, true, vod.segments};
        bogus.complete = true;
        to_assembly_plan(bogus);
    }, "live snapshot");

    // ---- Implicit byte ranges: media and map, resolved in fetches ----
    auto ranged = build_assembly_plan(
        "#EXTM3U\n"
        "#EXT-X-MAP:URI=\"init.mp4\",BYTERANGE=\"8@0\"\n"
        "#EXT-X-BYTERANGE:4@8\nfile.m4s\n"
        "#EXT-X-MAP:URI=\"init.mp4\",BYTERANGE=\"4\"\n"
        "#EXT-X-BYTERANGE:3\nfile.m4s\n"
        "#EXT-X-ENDLIST\n", base, no_fetch);
    assert(ranged.segments[1].init->range.offset == 8); // implicit map offset
    assert(ranged.segments[1].media.range.offset == 12); // implicit media offset
    assert(ranged.fetches.size() == 4);
    assert(range_header(ranged.fetches[0].resource) == "bytes=0-7");
    assert(ranged.fetches[0].initialization);
    assert(range_header(ranged.fetches[1].resource) == "bytes=8-11");
    // Second init differs only by (implicitly resolved) range: re-emitted.
    assert(ranged.fetches[2].initialization);
    assert(range_header(ranged.fetches[2].resource) == "bytes=8-11");
    assert(range_header(ranged.fetches[3].resource) == "bytes=12-14");
    assert(valid_range_response(ranged.fetches[3].resource, 206, "bytes 12-14/99", 3));
    assert(!valid_range_response(ranged.fetches[3].resource, 200, "", 3));
    rejects([&] {
        build_assembly_plan("#EXTM3U\n#EXT-X-BYTERANGE:3\nx.ts\n", base, no_fetch);
    }, "predecessor");

    // ---- DASH template: init first, then segments in timeline order ----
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
    auto dash = build_assembly_plan(mpd, "https://cdn.example/live/manifest.mpd", no_fetch);
    assert(dash.kind == "dash" && dash.complete && !dash.live_snapshot);
    assert(dash.representation_id == "high" && dash.bandwidth == 180);
    assert(dash.fetches.size() == 4);
    assert(dash.fetches[0].initialization);
    assert(dash.fetches[0].resource.url ==
           "https://cdn.example/live/assets/video/high/init.mp4");
    assert(!dash.fetches[0].encrypted());
    assert(ends(dash.fetches[1].resource.url, "/high/008-100.m4s"));
    assert(ends(dash.fetches[2].resource.url, "/high/009-1100.m4s"));
    assert(ends(dash.fetches[3].resource.url, "/high/010-5000.m4s"));
    assert(dash.live.reload_url.empty());

    // DASH SegmentList: init range precedes media ranges, order preserved.
    auto list = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"10\">"
        "<SegmentList><Initialization sourceURL=\"shared.mp4\" range=\"0-9\"/>"
        "<SegmentURL media=\"shared.mp4\" mediaRange=\"10-19\"/>"
        "<SegmentURL media=\"shared.mp4\" mediaRange=\"20-29\"/>"
        "</SegmentList></Representation></AdaptationSet></Period></MPD>",
        base, no_fetch);
    assert(list.fetches.size() == 3 && list.fetches[0].initialization);
    assert(range_header(list.fetches[0].resource) == "bytes=0-9");
    assert(range_header(list.fetches[1].resource) == "bytes=10-19");
    assert(range_header(list.fetches[2].resource) == "bytes=20-29");

    // ---- Fail-closed: DRM / dynamic / unsupported at execution planning ----
    rejects([&] {
        build_assembly_plan("#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://key\"\nx.ts\n",
                            base, no_fetch);
    }, "DRM");
    rejects([&] {
        build_assembly_plan("#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"skd://key\"\nx.ts\n",
                            base, no_fetch);
    }, "DRM");
    rejects([&] {
        build_assembly_plan("<MPD type=\"dynamic\"><Period/></MPD>", base, no_fetch);
    }, "dynamic");
    rejects([&] {
        build_assembly_plan("<MPD><Period><AdaptationSet><Representation>"
                            "<ContentProtection/></Representation></AdaptationSet>"
                            "</Period></MPD>", base, no_fetch);
    }, "DRM");
    rejects([&] {
        build_assembly_plan("#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"key\"\n"
                            "#EXT-X-MAP:URI=\"init\"\nx.m4s\n", base, no_fetch);
    }, "explicit IV");
    rejects([&] {
        build_assembly_plan("#EXTM3U\n#EXT-X-PART:URI=\"x\"\na.ts\n", base, no_fetch);
    }, "partial");
    rejects([&] {
        build_assembly_plan("#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",URI=\"a.m3u8\"\n"
                            "#EXT-X-STREAM-INF:BANDWIDTH=10,AUDIO=\"a\"\nv.m3u8\n",
                            base, no_fetch);
    }, "A/V muxing");
    // Hand-built encrypted DASH bypassing the parser is still rejected.
    rejects([&] {
        ManifestPlan bogus{"dash", base, false, dash.segments};
        bogus.segments[0].key.uri = "https://cdn.example/key.bin";
        to_assembly_plan(bogus);
    }, "DASH");
    // Empty/unknown plans are rejected, never executed as zero-segment jobs.
    rejects([&] {
        ManifestPlan bogus{"hls", base, false, {}};
        to_assembly_plan(bogus);
    }, "no media segments");

    std::cout << "media execution fixture checks passed\n";
}
'''


class MediaExecutionTests(unittest.TestCase):
    def test_header_with_zig(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig c++ is not available")
        with tempfile.TemporaryDirectory(prefix="mydm-media-exec-") as tmp:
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
