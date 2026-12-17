"""Dynamic DASH live planning tests for media_parity.h; no GUI/network needed.

Covers the separate DashLiveSession planner (build_assembly_plan() and
parse_dash() still reject type="dynamic", unchanged): DashLiveDescriptor
parsing (minimumUpdatePeriod ISO8601 subset forms + rejections, bound,
availabilityStartTime presence, Period start/duration), append/dedupe
across successive MPD snapshots for SegmentTemplate and SegmentList,
unchanged-init suppression vs init-change re-emission, inconsistent
overlap / regression / gap rejection, completion on a static snapshot,
poll-delay clamps, Representation pinning, and multi-Period / A-V /
DRM still rejected.

Python reference: core/media.py parse_mpd() (snapshot-only) returns a
flat list of segment URLs -- it never inspects MPD @type,
minimumUpdatePeriod, or availabilityStartTime and has no reload loop, so
this native planner has no Python live counterpart; the dedupe key here
is the media URL+range (+key/init identity) actually carried by
media_parity::Segment (there is no timeline/$Time$ field on Segment).

Fetch/IO stays with the caller: snapshots are in-memory MPD texts fed
through build_dash_live_plan(), as a future main.cpp DASH live loop
reusing run_media_job()'s batch execution will supply them.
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
    return s.size() >= suffix.size() &&
           s.substr(s.size() - suffix.size()) == suffix;
}
static std::string templ_mpd(const std::string& type_attr, const std::string& mup,
                             uint64_t start_number, const std::string& timeline,
                             const std::string& init,
                             const std::string& media = "seg-$Number$-$Time$.m4s",
                             const std::string& rep_high = "v2",
                             const std::string& period_attrs = "",
                             const std::string& availability = "") {
    std::string mpd = "<MPD";
    if (!type_attr.empty()) mpd += " type=\"" + type_attr + "\"";
    if (!mup.empty()) mpd += " minimumUpdatePeriod=\"" + mup + "\"";
    if (!availability.empty()) mpd += " availabilityStartTime=\"" + availability + "\"";
    mpd += "><Period" + period_attrs + "><AdaptationSet>";
    mpd += "<SegmentTemplate timescale=\"1000\" startNumber=\"" +
           std::to_string(start_number) + "\" media=\"" + media + "\"";
    if (!init.empty()) mpd += " initialization=\"" + init + "\"";
    mpd += "><SegmentTimeline>" + timeline + "</SegmentTimeline></SegmentTemplate>";
    mpd += "<Representation id=\"v1\" bandwidth=\"100\"/>";
    mpd += "<Representation id=\"" + rep_high + "\" bandwidth=\"200\"/>";
    mpd += "</AdaptationSet></Period></MPD>";
    return mpd;
}
static std::string list_mpd(const std::string& type_attr,
                            const std::string& entries,
                            const std::string& init = "init.mp4") {
    std::string mpd = "<MPD";
    if (!type_attr.empty()) mpd += " type=\"" + type_attr + "\"";
    mpd += "><Period><AdaptationSet><SegmentList>";
    if (!init.empty()) mpd += "<Initialization sourceURL=\"" + init + "\"/>";
    mpd += entries;
    mpd += "</SegmentList><Representation id=\"v2\" bandwidth=\"200\"/>";
    mpd += "</AdaptationSet></Period></MPD>";
    return mpd;
}

int main() {
    const std::string base = "https://cdn.example/live/manifest.mpd";

    // ---- Descriptor parsing: valid minimumUpdatePeriod forms ----
    auto desc = [&](const std::string& mup) {
        return parse_dash_live(
            templ_mpd("dynamic", mup, 10, "<S t=\"0\" d=\"1000\"/>", "init.mp4"),
            base).dash_live;
    };
    assert(desc("PT5S").update_period_seconds == 5 && desc("PT5S").has_update_period);
    assert(desc("PT1M30S").update_period_seconds == 90);
    assert(desc("PT1H").update_period_seconds == 3600); // bound is inclusive
    assert(desc("PT0.5S").update_period_seconds == 0.5);
    assert(desc("PT2.5S").update_period_seconds == 2.5);
    assert(desc("PT59M59.5S").update_period_seconds == 3599.5);
    assert(desc("PT30M0.5S").update_period_seconds == 1800.5);
    assert(desc("PT0S").has_update_period && desc("PT0S").update_period_seconds == 0);
    {
        auto d = desc("");
        assert(!d.has_update_period && d.update_period_seconds == 0);
        assert(d.live_snapshot && d.dynamic_mpd && !d.complete);
        assert(d.mpd_type == "dynamic" && d.reload_url == base);
        assert(d.source_url == base && d.has_segments && d.segment_count == 1);
        assert(d.representation_id == "v2" && d.bandwidth == 200);
        assert(!d.has_availability_start_time);
    }
    {
        auto d = parse_dash_live(
            templ_mpd("dynamic", "PT5S", 10, "<S t=\"0\" d=\"1000\"/>", "init.mp4",
                      "seg-$Number$-$Time$.m4s", "v2",
                      " start=\"PT10S\" duration=\"PT1M30.5S\"",
                      "2026-01-01T00:00:00Z"),
            base).dash_live;
        assert(d.has_availability_start_time &&
               d.availability_start_time == "2026-01-01T00:00:00Z");
        assert(d.has_period_start && d.period_start_seconds == 10);
        assert(d.has_period_duration && d.period_duration_seconds == 90.5);
    }
    // ---- Descriptor parsing: rejected unsupported forms (fail closed) ----
    for (const std::string& bad : {"P1D", "PT1D", "P1W", "PT1.5H", "PT1.5M",
                                   "PT5", "PT", "PT5X", "PT-5S", "PT5M1H",
                                   "PT1H1H", "PT1,5S", "PT.5S", "PT5.S",
                                   "PT5S5S", "PT+5S"}) {
        rejects([&] { desc(bad); }, "minimumUpdatePeriod");
    }
    for (const std::string& over : {"PT7200S", "PT1H0M1S", "PT1H2M3.5S"}) {
        rejects([&] { desc(over); }, "3600");
    }
    rejects([&] {
        parse_dash_live(templ_mpd("dynamic", "PT5S", 10, "<S t=\"0\" d=\"1\"/>",
                                  "init.mp4", "seg-$Number$.m4s", "v2",
                                  " duration=\"PT1.5H\""), base);
    }, "Period duration");
    rejects([&] {
        parse_dash_live(templ_mpd("dynamic", "PT5S", 10, "<S t=\"0\" d=\"1\"/>",
                                  "init.mp4", "seg-$Number$.m4s", "v2",
                                  " start=\"P1D\""), base);
    }, "Period start");
    rejects([&] {
        parse_dash_live(templ_mpd("weird", "PT5S", 10, "<S t=\"0\" d=\"1\"/>",
                                  "init.mp4"), base);
    }, "MPD type");

    // ---- Poll delay: ceil(update period) clamped to [1,300], default 2 ----
    assert(dash_live_poll_delay_seconds(false, 0) == 2);
    assert(dash_live_poll_delay_seconds(true, 0) == 2);
    assert(dash_live_poll_delay_seconds(true, 0.5) == 1);
    assert(dash_live_poll_delay_seconds(true, 2.5) == 3); // ceil, not floor
    assert(dash_live_poll_delay_seconds(true, 5) == 5);
    assert(dash_live_poll_delay_seconds(true, 60) == 60);
    assert(dash_live_poll_delay_seconds(true, 300) == 300);
    assert(dash_live_poll_delay_seconds(true, 9999) == 300); // upper clamp
    assert(dash_live_poll_delay_seconds(true, 5, true) == 0); // complete
    {
        DashLiveSession fresh_session;
        assert(!fresh_session.started && !fresh_session.is_complete());
        assert(fresh_session.next_poll_delay_seconds() == 2);
    }

    // ---- Static entry points unchanged: dynamic still rejected there ----
    const std::string dyn1 = templ_mpd(
        "dynamic", "PT5S", 10, "<S t=\"0\" d=\"1000\" r=\"1\"/>", "init.mp4",
        "seg-$Number$-$Time$.m4s", "v2", " start=\"PT10S\" duration=\"PT60S\"",
        "2026-01-01T00:00:00Z");
    rejects([&] { parse_dash(dyn1, base); }, "dynamic");
    rejects([&] { build_assembly_plan(dyn1, base, no_fetch); }, "dynamic");

    // ---- Template session: append/dedupe, init suppression, gap, completion ----
    DashLiveSession session;
    auto p1 = build_dash_live_plan(dyn1, base);
    assert(p1.kind == "dash" && p1.live_snapshot && !p1.complete && !p1.end_list);
    assert(p1.dash_live.live_snapshot && !p1.dash_live.complete &&
           p1.dash_live.reload_url == base);
    assert(p1.dash_live.update_period_seconds == 5 && p1.dash_live.has_update_period);
    assert(p1.representation_id == "v2" && p1.bandwidth == 200);
    assert(p1.segments.size() == 2 && p1.segments[0].sequence == 10 &&
           p1.segments[1].sequence == 11);
    DashLiveIngest r1 = session.ingest(p1);
    assert(r1.fetches.size() == 3 && r1.segments.size() == 2); // init, seg10, seg11
    assert(r1.fetches[0].initialization && ends(r1.fetches[0].resource.url, "/init.mp4"));
    assert(ends(r1.fetches[1].resource.url, "/seg-10-0.m4s") &&
           ends(r1.fetches[2].resource.url, "/seg-11-1000.m4s"));
    assert(!r1.complete && r1.live_snapshot && !r1.duplicate_snapshot);
    assert(r1.snapshot_count == 1 && r1.emitted_count == 2);
    assert(r1.poll_delay_seconds == 5 && session.next_poll_delay_seconds() == 5);
    assert(r1.reload_url == base && session.reload_url == base);
    assert(session.representation_id == "v2" && session.bandwidth == 200);

    // seg11 overlaps unchanged; seg12/seg13 new; init suppressed.
    auto p2 = build_dash_live_plan(
        templ_mpd("dynamic", "PT5S", 11, "<S t=\"1000\" d=\"1000\" r=\"2\"/>",
                  "init.mp4"), base);
    DashLiveIngest r2 = session.ingest(p2);
    assert(r2.fetches.size() == 2 && r2.segments.size() == 2);
    assert(!r2.fetches[0].initialization &&
           ends(r2.fetches[0].resource.url, "/seg-12-2000.m4s") &&
           ends(r2.fetches[1].resource.url, "/seg-13-3000.m4s"));
    assert(r2.segments[0].sequence == 12 && r2.emitted_count == 4);

    // Exact re-poll (free-function form): emits nothing, not an error.
    DashLiveIngest dup = ingest_dash_live_snapshot(session, p2);
    assert(dup.fetches.empty() && dup.segments.empty() && dup.duplicate_snapshot);
    assert(!dup.complete && dup.snapshot_count == 3 && dup.emitted_count == 4);

    // Sequence gap (13 -> 20): rejected, session untouched, ingest resumes.
    auto gap = build_dash_live_plan(
        templ_mpd("dynamic", "PT5S", 20, "<S t=\"20000\" d=\"1000\"/>", "init.mp4"),
        base);
    rejects([&] { session.ingest(gap); }, "gap");
    assert(session.snapshot_count == 3 && session.emitted_count == 4);
    // Fully slid window (14 == last+1, no overlap): contiguous, accepted.
    auto p3 = build_dash_live_plan(
        templ_mpd("dynamic", "PT5S", 14, "<S t=\"4000\" d=\"1000\" r=\"1\"/>",
                  "init.mp4"), base);
    DashLiveIngest r3 = session.ingest(p3);
    assert(r3.fetches.size() == 2 && r3.segments.size() == 2 &&
           ends(r3.fetches[0].resource.url, "/seg-14-4000.m4s"));

    // Init change at the boundary: re-emitted before its first media.
    auto p4 = build_dash_live_plan(
        templ_mpd("dynamic", "PT5S", 16, "<S t=\"6000\" d=\"1000\" r=\"1\"/>",
                  "init2.mp4"), base);
    DashLiveIngest r4 = session.ingest(p4);
    assert(r4.fetches.size() == 3 && r4.fetches[0].initialization &&
           ends(r4.fetches[0].resource.url, "/init2.mp4") &&
           ends(r4.fetches[1].resource.url, "/seg-16-6000.m4s"));
    assert(session.last_emitted_init &&
           ends(session.last_emitted_init->url, "/init2.mp4"));

    // Completion on a static snapshot: only the new tail is emitted.
    auto p5 = build_dash_live_plan(
        templ_mpd("static", "", 18, "<S t=\"8000\" d=\"1000\"/>", "init2.mp4"),
        base);
    assert(!p5.live_snapshot && p5.complete && p5.end_list);
    assert(p5.dash_live.complete && !p5.dash_live.live_snapshot &&
           p5.dash_live.reload_url.empty());
    DashLiveIngest fin = session.ingest(p5);
    assert(fin.fetches.size() == 1 && ends(fin.fetches[0].resource.url, "/seg-18-8000.m4s"));
    assert(fin.complete && !fin.live_snapshot && fin.has_new_segments());
    assert(session.is_complete() && fin.poll_delay_seconds == 0 &&
           session.next_poll_delay_seconds() == 0);
    assert(fin.reload_url.empty() && session.reload_url.empty());
    rejects([&] { session.ingest(p5); }, "complete");

    // ---- Inconsistent overlap, regression, representation change ----
    {
        DashLiveSession s;
        s.ingest(build_dash_live_plan(
            templ_mpd("dynamic", "PT5S", 10, "<S t=\"0\" d=\"1000\" r=\"1\"/>",
                      "init.mp4"), base));
        // Same sequences, different media URLs: inconsistent overlap.
        auto conflicting = build_dash_live_plan(
            templ_mpd("dynamic", "PT5S", 10, "<S t=\"0\" d=\"1000\" r=\"2\"/>",
                      "init.mp4", "alt-$Number$-$Time$.m4s"), base);
        rejects([&] { s.ingest(conflicting); }, "inconsistent");
        assert(s.snapshot_count == 1 && s.emitted_count == 2);
        // Same media, changed init on an already-emitted segment.
        auto init_conflict = build_dash_live_plan(
            templ_mpd("dynamic", "PT5S", 10, "<S t=\"0\" d=\"1000\" r=\"2\"/>",
                      "other.mp4"), base);
        rejects([&] { s.ingest(init_conflict); }, "inconsistent");
        // Window moved backwards (first sequence 9 < 10).
        auto regressed = build_dash_live_plan(
            templ_mpd("dynamic", "PT5S", 9, "<S t=\"900\" d=\"1000\" r=\"1\"/>",
                      "init.mp4"), base);
        rejects([&] { s.ingest(regressed); }, "regress");
        // Selected Representation changed between snapshots.
        auto rep_changed = build_dash_live_plan(
            templ_mpd("dynamic", "PT5S", 12, "<S t=\"2000\" d=\"1000\"/>",
                      "init.mp4", "seg-$Number$-$Time$.m4s", "vX"), base);
        rejects([&] { s.ingest(rep_changed); }, "representation");
        assert(s.snapshot_count == 1 && s.emitted_count == 2);
        // Session still usable after every rejection above.
        auto ok = build_dash_live_plan(
            templ_mpd("dynamic", "PT5S", 12, "<S t=\"2000\" d=\"1000\"/>",
                      "init.mp4"), base);
        DashLiveIngest okr = s.ingest(ok);
        assert(okr.fetches.size() == 1 && !okr.complete);
    }

    // ---- Poll delay from snapshots: absent, fractional, over-clamp ----
    {
        DashLiveSession absent;
        absent.ingest(build_dash_live_plan(
            templ_mpd("dynamic", "", 10, "<S t=\"0\" d=\"1000\"/>", "init.mp4"),
            base));
        assert(!absent.has_update_period && absent.next_poll_delay_seconds() == 2);
        DashLiveSession frac;
        frac.ingest(build_dash_live_plan(
            templ_mpd("dynamic", "PT0.5S", 10, "<S t=\"0\" d=\"1000\"/>",
                      "init.mp4"), base));
        assert(frac.has_update_period && frac.next_poll_delay_seconds() == 1);
        DashLiveSession huge; // 400s <= 3600 descriptor bound, poll clamps
        huge.ingest(build_dash_live_plan(
            templ_mpd("dynamic", "PT400S", 10, "<S t=\"0\" d=\"1000\"/>",
                      "init.mp4"), base));
        assert(huge.update_period_seconds == 400 &&
               huge.next_poll_delay_seconds() == 300);
    }

    // ---- SegmentList: overlap dedupe; no-overlap append unverifiable ----
    {
        DashLiveSession s;
        auto l1 = build_dash_live_plan(list_mpd(
            "dynamic",
            "<SegmentURL media=\"a.m4s\"/><SegmentURL media=\"b.m4s\"/>"
            "<SegmentURL media=\"c.m4s\"/>"), base);
        DashLiveIngest lr1 = s.ingest(l1);
        assert(lr1.fetches.size() == 4 && lr1.fetches[0].initialization);
        auto l2 = build_dash_live_plan(list_mpd(
            "dynamic",
            "<SegmentURL media=\"b.m4s\"/><SegmentURL media=\"c.m4s\"/>"
            "<SegmentURL media=\"d.m4s\"/>"), base);
        DashLiveIngest lr2 = s.ingest(l2);
        assert(lr2.fetches.size() == 1 &&
               ends(lr2.fetches[0].resource.url, "/d.m4s"));
        // Window slid past d with no overlap and no sequences: fail closed.
        auto slid = build_dash_live_plan(list_mpd(
            "dynamic",
            "<SegmentURL media=\"e.m4s\"/><SegmentURL media=\"f.m4s\"/>"), base);
        rejects([&] { s.ingest(slid); }, "gap");
        assert(s.emitted_count == 4);
        auto l3 = build_dash_live_plan(list_mpd(
            "dynamic",
            "<SegmentURL media=\"d.m4s\"/><SegmentURL media=\"e.m4s\"/>"), base);
        DashLiveIngest lr3 = s.ingest(l3);
        assert(lr3.fetches.size() == 1 &&
               ends(lr3.fetches[0].resource.url, "/e.m4s"));
        // Completion via the legacy static entry (build_assembly_plan plan
        // ingested into a DASH live session: complete via end_list/complete).
        auto statik = build_assembly_plan(list_mpd(
            "", "<SegmentURL media=\"e.m4s\"/><SegmentURL media=\"f.m4s\"/>"),
            base, no_fetch);
        assert(statik.kind == "dash" && statik.complete && statik.end_list);
        DashLiveIngest lfin = s.ingest(statik);
        assert(lfin.fetches.size() == 1 && lfin.complete && s.is_complete());
    }

    // Duplicate identity within one snapshot is ambiguous: reject.
    {
        DashLiveSession s;
        auto dup_plan = build_dash_live_plan(list_mpd(
            "dynamic",
            "<SegmentURL media=\"a.m4s\"/><SegmentURL media=\"a.m4s\"/>"), base);
        rejects([&] { s.ingest(dup_plan); }, "duplicate");
        assert(!s.started);
    }

    // ManifestPlan overload of the session ingest.
    {
        DashPlan dash = parse_dash_live(dyn1, base);
        ManifestPlan mp;
        mp.kind = "dash";
        mp.source_url = base;
        mp.live_snapshot = true;
        mp.segments = dash.segments;
        mp.end_list = false;
        mp.complete = false;
        mp.live.live_snapshot = true;
        mp.live.playlist_url = base;
        mp.live.reload_url = base;
        mp.live.has_segments = true;
        mp.representation_id = dash.representation_id;
        mp.bandwidth = dash.bandwidth;
        mp.dash_live = dash.dash_live;
        DashLiveSession s;
        DashLiveIngest vr = ingest_dash_live_snapshot(s, mp);
        assert(vr.fetches.size() == 3 && !vr.complete && vr.poll_delay_seconds == 5);
    }

    // ---- Still rejected in the live entry: multi-Period, A/V, DRM ----
    rejects([&] {
        build_dash_live_plan(
            "<MPD type=\"dynamic\" minimumUpdatePeriod=\"PT5S\">"
            "<Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
            "<SegmentList><SegmentURL media=\"a.m4s\"/></SegmentList>"
            "</Representation></AdaptationSet></Period><Period/></MPD>", base);
    }, "multi-Period");
    rejects([&] {
        build_dash_live_plan(
            "<MPD type=\"dynamic\" minimumUpdatePeriod=\"PT5S\">"
            "<Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
            "<SegmentList><SegmentURL media=\"a.m4s\"/></SegmentList>"
            "</Representation></AdaptationSet>"
            "<AdaptationSet><Representation id=\"a\" bandwidth=\"1\">"
            "<SegmentList><SegmentURL media=\"b.m4s\"/></SegmentList>"
            "</Representation></AdaptationSet></Period></MPD>", base);
    }, "A/V muxing");
    rejects([&] {
        build_dash_live_plan(
            "<MPD type=\"dynamic\" minimumUpdatePeriod=\"PT5S\">"
            "<Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
            "<ContentProtection/>"
            "<SegmentList><SegmentURL media=\"a.m4s\"/></SegmentList>"
            "</Representation></AdaptationSet></Period></MPD>", base);
    }, "DRM");
    // Non-DASH plans are not DashLiveSession input.
    {
        DashLiveSession s;
        auto hls = build_assembly_plan("#EXTM3U\na.ts\n", base, no_fetch);
        rejects([&] { s.ingest(hls); }, "DASH");
    }

    std::cout << "media dash live fixture checks passed\n";
}
'''


class MediaDashLiveTests(unittest.TestCase):
    def test_header_with_zig(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig c++ is not available")
        with tempfile.TemporaryDirectory(prefix="mydm-media-dash-live-") as tmp:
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
