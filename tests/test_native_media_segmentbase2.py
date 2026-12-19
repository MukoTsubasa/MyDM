"""Executable DASH SegmentBase separate-file-init tests for media_parity.h.

Covers the @range-absent Initialization form added to parse_dash_impl() in
native/media_parity.h: Initialization @sourceURL names a whole-file init
resource (no Range), media segments are byte ranges on the distinct
BaseURL-chain media resource, indexRange sits on that media file, and the
proven media-start anchors are (a) indexRange at offset 0 (implicit @d
follows it) or (b) an explicit first S @range/@mediaRange at offset 0 or
exactly at indexRange end, thereafter contiguous. Unprovable shapes fail
closed (missing/directory/same-file media BaseURL, bare @d with a non-zero
indexRange offset, overlapping index/media, non-contiguous explicit
ranges, ambiguous sibling schemes, missing timeline/indexRange, dynamic,
DRM). The single-file @range form is asserted unchanged in one fixture.

Python comparison: core/media.py parse_mpd() (lines 118-154) handles only
SegmentURL lists (lines 143-149) and SegmentTemplate expansion
(_expand_segment_template, lines 157-210) and returns a flat list of
segment URLs; download_media() even sets init_segment = None for DASH
(line 232). It never looks for SegmentBase, Initialization @sourceURL/
@range, or indexRange, so there is no Python SegmentBase counterpart in
either form; this behavior is native-planner only and reuses the existing
Segment.init / AssemblyPlan executor shape (whole-resource init items
already occur for SegmentList), so no executor change is needed.
Design references are the ISO/IEC 23009-1 SegmentBase/Initialization
semantics documented in the media_parity.h header comment.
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
#include <string>
#include <utility>
using namespace media_parity;

template <typename Fn>
void rejects(Fn fn, const std::string& match) {
    try { fn(); }
    catch (const Error& error) {
        std::string what = error.what();
        if (what.find(match) == std::string::npos)
            std::cerr << "error '" << what << "' lacks '" << match << "'\n";
        assert(what.find(match) != std::string::npos);
        return;
    }
    std::cerr << "expected planner error containing: " << match << "\n";
    assert(false && "expected an explicit planner error");
}
static auto no_fetch = [](const std::string&) -> std::pair<std::string, std::string> {
    assert(false && "no variant fetch expected");
    return {};
};

int main() {
    const std::string base = "https://cdn.example/live/manifest.mpd";

    // ---- Separate init file + media file, indexRange at media offset 0 ----
    // Init: whole init.mp4 (no range). Media file layout:
    // index 0-99 | media 100-199, 200-299, 300-349 (bare @d after index).
    const std::string mpd =
        "<MPD><BaseURL>assets/</BaseURL><Period><AdaptationSet>"
        "<BaseURL>video/</BaseURL>"
        "<Representation id=\"v\" bandwidth=\"10\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S t=\"0\" d=\"100\" r=\"1\"/><S d=\"50\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>";
    const std::string media_url =
        "https://cdn.example/live/assets/video/media.mp4";
    const std::string init_url =
        "https://cdn.example/live/assets/video/init.mp4";
    auto dash = parse_dash(mpd, base);
    assert(!dash.live_snapshot && dash.dash_live.complete &&
           !dash.dash_live.dynamic_mpd && !dash.dash_live.live_snapshot &&
           dash.dash_live.reload_url.empty() &&
           dash.dash_live.has_segments && dash.dash_live.segment_count == 3);
    assert(dash.representation_id == "v" && dash.bandwidth == 10 &&
           dash.segments.size() == 3);
    for (size_t i = 0; i < 3; ++i) {
        assert(dash.segments[i].sequence == i);
        assert(dash.segments[i].media.url == media_url);
        assert(dash.segments[i].init.has_value());
        assert(dash.segments[i].init->url == init_url);
        assert(!dash.segments[i].init->range.present); // whole-file init
        assert(range_header(*dash.segments[i].init).empty());
        assert(dash.segments[i].key.uri.empty() &&
               dash.segments[i].init_key.uri.empty());
    }
    assert(range_header(dash.segments[0].media) == "bytes=100-199");
    assert(range_header(dash.segments[1].media) == "bytes=200-299");
    assert(range_header(dash.segments[2].media) == "bytes=300-349");

    // Executable plan: whole-file init fetch first, then media in order.
    auto plan = build_assembly_plan(mpd, base, no_fetch);
    assert(plan.kind == "dash" && plan.complete && plan.end_list &&
           !plan.live_snapshot && plan.dash_live.complete &&
           plan.dash_live.segment_count == 3 && plan.fetches.size() == 4);
    assert(plan.fetches[0].initialization &&
           plan.fetches[0].resource.url == init_url &&
           range_header(plan.fetches[0].resource).empty() &&
           !plan.fetches[0].encrypted() &&
           plan.fetches[0].resource.url != plan.fetches[1].resource.url);
    // Whole-resource init: plain 200 (no Range) is the valid response.
    assert(valid_range_response(plan.fetches[0].resource, 200, "", 12345));
    assert(!valid_range_response(plan.fetches[0].resource, 206,
                                 "bytes 0-99/12345", 100));
    assert(!plan.fetches[1].initialization &&
           plan.fetches[1].resource.url == media_url &&
           range_header(plan.fetches[1].resource) == "bytes=100-199" &&
           plan.fetches[1].sequence == 0 &&
           range_header(plan.fetches[2].resource) == "bytes=200-299" &&
           range_header(plan.fetches[3].resource) == "bytes=300-349");
    assert(valid_range_response(plan.fetches[1].resource, 206,
                                "bytes 100-199/350", 100));
    auto live_static = build_dash_live_plan(mpd, base);
    assert(live_static.complete && live_static.end_list &&
           !live_static.live_snapshot && live_static.dash_live.complete &&
           live_static.fetches.size() == 4);

    // ---- Full BaseURL chain: MPD > Period > Adaptation > Representation ----
    // Adaptation-level SegmentBase inherited by the Representation; both
    // the init @sourceURL and the media BaseURL resolve through the chain.
    auto chained = parse_dash(
        "<MPD><BaseURL>root/</BaseURL><Period><BaseURL>p/</BaseURL>"
        "<AdaptationSet><BaseURL>a/</BaseURL>"
        "<SegmentBase indexRange=\"0-9\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"5\"/></SegmentTimeline></SegmentBase>"
        "<Representation id=\"v\" bandwidth=\"5\">"
        "<BaseURL>media.mp4</BaseURL></Representation>"
        "</AdaptationSet></Period></MPD>",
        "https://cdn.example/x/manifest.mpd");
    assert(chained.segments.size() == 1);
    assert(chained.segments[0].media.url ==
           "https://cdn.example/x/root/p/a/media.mp4");
    assert(chained.segments[0].init->url ==
           "https://cdn.example/x/root/p/a/init.mp4");
    assert(range_header(chained.segments[0].media) == "bytes=10-14");

    // ---- indexRange carried on Initialization (not SegmentBase) ----
    auto init_index = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase>"
        "<Initialization sourceURL=\"init.mp4\" indexRange=\"0-9\"/>"
        "<SegmentTimeline><S d=\"5\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(init_index.segments.size() == 1 &&
           range_header(init_index.segments[0].media) == "bytes=10-14" &&
           !init_index.segments[0].init->range.present);

    // ---- Explicit ranges, index not at 0: [styp 0-15][sidx 16-99][media] ----
    auto explicit_dash = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"16-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline>"
        "<S d=\"100\" range=\"100-199\"/><S d=\"50\" mediaRange=\"200-249\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(explicit_dash.segments.size() == 2 &&
           explicit_dash.segments[0].media.url ==
               "https://cdn.example/live/media.mp4" &&
           range_header(explicit_dash.segments[0].media) == "bytes=100-199" &&
           range_header(explicit_dash.segments[1].media) == "bytes=200-249" &&
           !explicit_dash.segments[0].init->range.present);

    // ---- Explicit ranges anchored at 0, index after all media ----
    auto index_after = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"250-259\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline>"
        "<S d=\"100\" range=\"0-99\"/><S d=\"50\" range=\"100-149\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(index_after.segments.size() == 2 &&
           range_header(index_after.segments[0].media) == "bytes=0-99" &&
           range_header(index_after.segments[1].media) == "bytes=100-149");

    // ---- Single-file form unchanged (@range present, @sourceURL=media) ----
    auto single = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"movie.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(single.segments.size() == 1 &&
           single.segments[0].media.url ==
               "https://cdn.example/live/movie.mp4" &&
           single.segments[0].init->url ==
               single.segments[0].media.url &&
           range_header(*single.segments[0].init) == "bytes=0-99" &&
           range_header(single.segments[0].media) == "bytes=110-119");

    // ---- Rejections: unprovable separate-file shapes ----
    // @sourceURL resolves to the media BaseURL itself: whole-file init
    // would overlap every media range (committed decision: reject).
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"media.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");
    rejects([&] { parse_dash( // same, spelled ./media.mp4
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"./media.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");
    rejects([&] { parse_dash( // no @sourceURL: init defaults to media file
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");
    rejects([&] { parse_dash( // no BaseURL chain at all (legacy fixture)
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");
    rejects([&] { parse_dash( // media BaseURL is a directory
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>video/</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");
    rejects([&] { parse_dash( // init @sourceURL is a directory
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"initdir/\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");

    // ---- Rejections: shape / anchors / overlaps ----
    rejects([&] { parse_dash( // timeline missing: index-only unsupported
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "requires a SegmentTimeline");
    rejects([&] { parse_dash( // indexRange missing (required, no sidx parse)
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase>"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "requires indexRange");
    rejects([&] { parse_dash( // bare @d, index not at 0: start unprovable
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"16-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"100\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "explicit @range");
    rejects([&] { parse_dash( // bare @d, index at end: also explicit-only
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"250-259\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "explicit @range");
    rejects([&] { parse_dash( // zero-length timeline entry
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"0\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "byte length");
    rejects([&] { parse_dash( // explicit media overlaps the index
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"100-199\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"150\" range=\"0-149\"/></SegmentTimeline>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "indexRange overlaps a media");
    rejects([&] { parse_dash( // explicit gap between media segments
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"100\" range=\"100-199\"/>"
        "<S d=\"50\" range=\"210-259\"/></SegmentTimeline>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "non-contiguous");
    rejects([&] { parse_dash( // first explicit range on no proven anchor
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"16-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"100\" range=\"120-219\"/></SegmentTimeline>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "non-contiguous");

    // ---- Rejections: ambiguous siblings ----
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "<SegmentList><SegmentURL media=\"a.m4s\"/></SegmentList>"
        "</Representation></AdaptationSet></Period></MPD>", base); }, "ambiguous");
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentTemplate media=\"x-$Number$\" duration=\"1\"/>"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); }, "ambiguous");

    // ---- Rejections: dynamic (both entry points), DRM; multi-Period selects ----
    const std::string dyn =
        "<MPD type=\"dynamic\" minimumUpdatePeriod=\"PT5S\"><Period>"
        "<AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>";
    rejects([&] { parse_dash(dyn, base); }, "dynamic");
    rejects([&] { build_assembly_plan(dyn, base, no_fetch); }, "dynamic");
    rejects([&] { build_dash_live_plan(dyn, base); },
            "dynamic DASH SegmentBase");
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<ContentProtection/>"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); }, "DRM");
    // Multi-Period selects the longest Period; an empty trailing Period has
    // no span, so the populated first Period wins instead of a refusal.
    auto multi = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period><Period/></MPD>", base);
    assert(multi.representation_id == "v");

    std::cout << "media segmentbase2 fixture checks passed\n";
}
'''


class MediaSegmentBase2Tests(unittest.TestCase):
    def test_header_with_zig(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig c++ is not available")
        with tempfile.TemporaryDirectory(prefix="mydm-media-segmentbase2-") as tmp:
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
