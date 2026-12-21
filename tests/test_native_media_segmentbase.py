"""Executable DASH SegmentBase (single-file) tests for media_parity.h.

Covers the static SegmentBase planner added to parse_dash_impl():
init-range + indexRange + SegmentTimeline byte ranges (S @d as lengths,
cumulative and contiguous, with an explicit S @range/@mediaRange form),
init fetch first via Segment.init, contiguous sequences, static
completion flags, BaseURL/indexRange inheritance, and fail-closed
rejections (ambiguous siblings, missing indexRange/timeline/init range,
bad/zero/overlapping/out-of-order ranges, dynamic, DRM, multi-Period, A/V).

Python comparison: core/media.py parse_mpd() (lines 118-154) handles only
SegmentURL lists and SegmentTemplate expansion (_expand_segment_template)
and returns a flat list of segment URLs -- it never looks for SegmentBase,
Initialization ranges, or indexRange, so there is no Python SegmentBase
counterpart; this behavior is native-planner only and produces the same
AssemblyPlan shape (init-first fetches with resolved byte ranges) that the
existing SegmentList/SegmentTemplate executor path in main.cpp consumes.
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
        assert(what.find(match) != std::string::npos);
        if (what.find(match) == std::string::npos)
            std::cerr << "error '" << what << "' lacks '" << match << "'\n";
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

    // ---- Single-file SegmentBase: init + index adjacency + 3 segments ----
    // Layout: init 0-99 | index 100-109 | media 110-209, 210-309, 310-359.
    const std::string mpd =
        "<MPD><BaseURL>assets/</BaseURL><Period><AdaptationSet>"
        "<BaseURL>video/</BaseURL>"
        "<Representation id=\"v\" bandwidth=\"10\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"movie.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S t=\"0\" d=\"100\" r=\"1\"/><S d=\"50\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>";
    const std::string movie = "https://cdn.example/live/assets/video/movie.mp4";
    auto dash = parse_dash(mpd, base);
    assert(dash.live_snapshot == false);
    assert(dash.dash_live.complete && !dash.dash_live.dynamic_mpd &&
           !dash.dash_live.live_snapshot && dash.dash_live.reload_url.empty());
    assert(dash.dash_live.has_segments && dash.dash_live.segment_count == 3);
    assert(dash.representation_id == "v" && dash.bandwidth == 10);
    assert(dash.segments.size() == 3);
    for (size_t i = 0; i < 3; ++i) {
        assert(dash.segments[i].sequence == i); // contiguous, 0-based
        assert(dash.segments[i].media.url == movie);
        assert(dash.segments[i].init.has_value());
        assert(dash.segments[i].init->url == movie);
        assert(range_header(*dash.segments[i].init) == "bytes=0-99");
        // DASH parser has no key mechanism (DRM/encrypted DASH rejected):
        // init and media keys are clear.
        assert(dash.segments[i].key.uri.empty());
        assert(dash.segments[i].init_key.uri.empty());
    }
    assert(range_header(dash.segments[0].media) == "bytes=110-209");
    assert(range_header(dash.segments[1].media) == "bytes=210-309");
    assert(range_header(dash.segments[2].media) == "bytes=310-359");

    // Executable plan: init fetch interleaved first, then media in order.
    auto plan = build_assembly_plan(mpd, base, no_fetch);
    assert(plan.kind == "dash" && plan.complete && plan.end_list &&
           !plan.live_snapshot);
    assert(plan.dash_live.complete && !plan.dash_live.live_snapshot &&
           plan.dash_live.segment_count == 3);
    assert(plan.fetches.size() == 4);
    assert(plan.fetches[0].initialization &&
           plan.fetches[0].resource.url == movie &&
           range_header(plan.fetches[0].resource) == "bytes=0-99" &&
           !plan.fetches[0].encrypted() && plan.fetches[0].key.uri.empty());
    assert(!plan.fetches[1].initialization &&
           range_header(plan.fetches[1].resource) == "bytes=110-209" &&
           plan.fetches[1].sequence == 0);
    assert(range_header(plan.fetches[2].resource) == "bytes=210-309" &&
           plan.fetches[2].sequence == 1);
    assert(range_header(plan.fetches[3].resource) == "bytes=310-359" &&
           plan.fetches[3].sequence == 2);
    assert(valid_range_response(plan.fetches[1].resource, 206,
                                "bytes 110-209/360", 100));
    assert(!valid_range_response(plan.fetches[1].resource, 200, "", 360));

    // Static SegmentBase also completes via the live entry point.
    auto live_static = build_dash_live_plan(mpd, base);
    assert(live_static.complete && live_static.end_list &&
           !live_static.live_snapshot && live_static.dash_live.complete &&
           live_static.fetches.size() == 4);

    // ---- Explicit S ranges (must be on the contiguous cursor) ----
    auto explicit_dash = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"movie.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline>"
        "<S t=\"0\" d=\"100\" range=\"110-209\"/><S d=\"50\" mediaRange=\"210-259\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(explicit_dash.segments.size() == 2);
    assert(range_header(explicit_dash.segments[0].media) == "bytes=110-209");
    assert(range_header(explicit_dash.segments[1].media) == "bytes=210-259");

    // ---- indexRange on Initialization (not SegmentBase) ----
    auto init_index = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase>"
        "<Initialization sourceURL=\"movie.mp4\" range=\"0-99\" indexRange=\"100-109\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base);
    assert(init_index.segments.size() == 1 &&
           range_header(init_index.segments[0].media) == "bytes=110-119");

    // ---- AdaptationSet-level SegmentBase inherited by Representation ----
    // (mirrors the existing SegmentList inheritance fixture; the full
    // BaseURL chain root->period->adaptation->representation still applies
    // to sourceURL resolution).
    auto inherited = parse_dash(
        "<MPD><Period><AdaptationSet><BaseURL>video/</BaseURL>"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"shared.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "<Representation id=\"v\" bandwidth=\"5\"><BaseURL>rep/</BaseURL>"
        "</Representation></AdaptationSet></Period></MPD>",
        "https://cdn.example/x/master.m3u8?token=old");
    assert(inherited.segments.size() == 1);
    assert(inherited.segments[0].media.url ==
           "https://cdn.example/x/video/rep/shared.mp4?token=old");
    assert(range_header(*inherited.segments[0].init) == "bytes=0-99");
    assert(range_header(inherited.segments[0].media) == "bytes=110-119");

    // ---- No sourceURL: media/init default to the BaseURL chain ----
    auto defaulted = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"5\">"
        "<BaseURL>movie.mp4</BaseURL>"
        "<SegmentBase indexRange=\"10-19\">"
        "<Initialization range=\"0-9\"/>"
        "<SegmentTimeline><S d=\"5\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>",
        "https://cdn.example/x/master.m3u8?token=old");
    assert(defaulted.segments[0].media.url ==
           "https://cdn.example/x/movie.mp4?token=old" &&
           defaulted.segments[0].init->url ==
               "https://cdn.example/x/movie.mp4?token=old");
    assert(range_header(defaulted.segments[0].media) == "bytes=20-24");

    // ---- No Initialization element: no init fetch, media after index ----
    auto no_init = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"5\">"
        "<BaseURL>movie.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-9\">"
        "<SegmentTimeline><S d=\"5\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>",
        "https://cdn.example/x/master.m3u8", no_fetch);
    assert(no_init.fetches.size() == 1 && !no_init.fetches[0].initialization &&
           range_header(no_init.fetches[0].resource) == "bytes=10-14" &&
           no_init.complete);

    // ---- Rejections: ambiguous siblings ----
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "<SegmentList><SegmentURL media=\"a.m4s\"/></SegmentList>"
        "</Representation></AdaptationSet></Period></MPD>", base); }, "ambiguous");
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentTemplate media=\"x-$Number$\" duration=\"1\"/>"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); }, "ambiguous");

    // ---- Rejections: shape (bare SegmentBase keeps failing, as before) ----
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation>"
        "<SegmentBase/></Representation></AdaptationSet></Period></MPD>", base); },
        "SegmentBase");
    rejects([&] { parse_dash( // indexRange missing (required by this design)
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase>"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "requires indexRange");
    rejects([&] { parse_dash( // timeline missing: index-only unsupported
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "requires a SegmentTimeline");
    rejects([&] { parse_dash( // init range missing in single-file form
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "Initialization requires @range");

    // ---- Rejections: bad / zero / overlapping / out-of-order ranges ----
    rejects([&] { parse_dash( // init range end before start
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"10-9\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "invalid DASH range");
    rejects([&] { parse_dash( // zero-length timeline entry
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"0\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "byte length");
    rejects([&] { parse_dash( // index overlaps init
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"90-120\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "indexRange overlaps the Initialization");
    rejects([&] { parse_dash( // index inside the media span
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"150-159\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"100\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "indexRange overlaps a media");
    rejects([&] { parse_dash( // explicit range off the contiguous cursor
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"100\" range=\"120-219\"/></SegmentTimeline>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "non-contiguous");
    rejects([&] { parse_dash( // explicit ranges overlap each other
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"100\" range=\"110-209\"/>"
        "<S d=\"100\" range=\"150-249\"/></SegmentTimeline>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>", base); },
        "non-contiguous");
    rejects([&] { parse_dash( // timeline @t goes backwards
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S t=\"0\" d=\"100\"/><S t=\"0\" d=\"100\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "out of order");

    // ---- Rejections: dynamic, DRM, A/V (still fail closed); multi-Period selects ----
    const std::string dyn =
        "<MPD type=\"dynamic\" minimumUpdatePeriod=\"PT5S\"><Period>"
        "<AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>";
    rejects([&] { parse_dash(dyn, base); }, "dynamic");
    rejects([&] { build_assembly_plan(dyn, base, no_fetch); }, "dynamic");
    rejects([&] { build_dash_live_plan(dyn, base); },
            "dynamic DASH SegmentBase");
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<ContentProtection/>"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); }, "DRM");
    // Multi-Period now selects the longest Period (empty second Period has
    // no span, so the populated first Period wins) instead of refusing.
    auto multi = parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period><Period/></MPD>", base);
    assert(multi.representation_id == "v");
    rejects([&] { parse_dash(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet>"
        "<AdaptationSet><Representation id=\"a\" bandwidth=\"1\"/></AdaptationSet>"
        "</Period></MPD>", base); }, "A/V muxing");

    std::cout << "media segmentbase fixture checks passed\n";
}
'''


class MediaSegmentBaseTests(unittest.TestCase):
    def test_header_with_zig(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig c++ is not available")
        with tempfile.TemporaryDirectory(prefix="mydm-media-segmentbase-") as tmp:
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
