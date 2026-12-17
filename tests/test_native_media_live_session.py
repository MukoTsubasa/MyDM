"""LiveSession planner tests for media_parity.h; no GUI or network needed.

Covers the pure live-reload planner built on AssemblyPlan/ManifestPlan
snapshots: append-only ingest, init dedupe vs init change, sliding-window
gap and regression rejection, inconsistent-overlap rejection, end-list
completion, bounded poll delay (incl. zero/absent), per-segment key
rotation and sequence-derived IV continuity across reload boundaries,
duplicate snapshots emitting nothing, and fail-closed reuse validation
(encrypted init without explicit IV, reload after completion). Fetch/IO
stays with the caller: snapshots here are in-memory playlist texts fed
through build_assembly_plan, as main.cpp's live loop will supply them.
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
    return s.size() >= suffix.size() &&
           s.substr(s.size() - suffix.size()) == suffix;
}
static AssemblyPlan snap(const std::string& text, const std::string& base) {
    return build_assembly_plan(text, base, no_fetch);
}

int main() {
    const std::string base = "https://cdn.example/live/list.m3u8";

    // ---- Poll delay: bounded, zero/absent default, complete = no poll ----
    assert(live_poll_delay_seconds(false, 0) == 2);
    assert(live_poll_delay_seconds(true, 0) == 2);   // explicit zero: default
    assert(live_poll_delay_seconds(false, 999) == 2); // absent wins over value
    assert(live_poll_delay_seconds(true, 1) == 1);
    assert(live_poll_delay_seconds(true, 6) == 6);
    assert(live_poll_delay_seconds(true, 999) == 30); // upper bound
    assert(live_poll_delay_seconds(true, 6, true) == 0); // complete: no poll
    {
        LiveSession fresh_session;
        assert(!fresh_session.started && fresh_session.next_poll_delay_seconds() == 2);
        assert(!fresh_session.is_complete());
    }

    // ---- Two-snapshot append-only ingest (overlap deduped) ----
    LiveSession session;
    auto s1 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:10\n#EXT-X-TARGETDURATION:6\n"
                   "#EXTINF:6,\ns10.ts\n#EXTINF:6,\ns11.ts\n", base);
    assert(s1.live_snapshot && !s1.complete);
    LiveIngest r1 = session.ingest(s1);
    assert(r1.fetches.size() == 2 && r1.segments.size() == 2);
    assert(ends(r1.fetches[0].resource.url, "/s10.ts") &&
           ends(r1.fetches[1].resource.url, "/s11.ts"));
    assert(!r1.complete && !r1.end_list && r1.live_snapshot);
    assert(!r1.duplicate_snapshot && r1.snapshot_count == 1);
    assert(r1.last_emitted_sequence && *r1.last_emitted_sequence == 11);
    assert(r1.poll_delay_seconds == 6 && session.next_poll_delay_seconds() == 6);
    assert(session.has_target_duration && session.target_duration == 6);
    assert(r1.reload_url == base && session.reload_url == base);
    assert(session.last_emitted_init == std::nullopt);

    // s11 overlaps (unchanged), s12/s13 are new: emit only the new fetches.
    auto s2 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:10\n#EXT-X-TARGETDURATION:6\n"
                   "s10.ts\ns11.ts\ns12.ts\ns13.ts\n", base);
    LiveIngest r2 = session.ingest(s2);
    assert(r2.fetches.size() == 2 && r2.segments.size() == 2);
    assert(r2.segments[0].sequence == 12 && r2.segments[1].sequence == 13);
    assert(ends(r2.fetches[0].resource.url, "/s12.ts"));
    assert(r2.snapshot_count == 2 && *r2.last_emitted_sequence == 13);

    // ---- Duplicate snapshot emits nothing (and is not an error) ----
    LiveIngest dup = session.ingest(s2);
    assert(dup.fetches.empty() && dup.segments.empty());
    assert(dup.duplicate_snapshot && !dup.has_new_segments() && !dup.complete);
    assert(dup.snapshot_count == 3 && *dup.last_emitted_sequence == 13);

    // ---- Sliding-window gap: rejected, session untouched, ingest resumes ----
    auto gap = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:15\ns15.ts\n", base);
    rejects([&] { session.ingest(gap); }, "gap");
    assert(session.snapshot_count == 3 && *session.last_emitted_sequence == 13);
    auto s3 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:13\ns13.ts\ns14.ts\n", base);
    LiveIngest r3 = session.ingest(s3); // contiguous append still works
    assert(r3.fetches.size() == 1 && ends(r3.fetches[0].resource.url, "/s14.ts"));
    assert(r3.snapshot_count == 4);
    // Absent target duration in s3 retains the last advertised value (6).
    assert(session.has_target_duration && session.target_duration == 6);

    // ---- Regression: last sequence going backwards fails closed ----
    auto regressed = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:10\ns10.ts\ns11.ts\ns12.ts\n",
                          base);
    rejects([&] { session.ingest(regressed); }, "regress");
    assert(session.snapshot_count == 4 && *session.last_emitted_sequence == 14);

    // ---- Overlapping inconsistent duplicate (same seq, different media) ----
    auto conflicting = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:13\ns13.ts\ns14-alt.ts\ns15.ts\n",
                            base);
    rejects([&] { session.ingest(conflicting); }, "inconsistent");
    assert(session.snapshot_count == 4 && *session.last_emitted_sequence == 14);

    // ---- Completion on #EXT-X-ENDLIST; reload after completion fails ----
    auto final_snap = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:14\ns14.ts\ns15.ts\n"
                           "#EXT-X-ENDLIST\n", base);
    assert(final_snap.end_list && final_snap.complete && !final_snap.live_snapshot);
    LiveIngest fin = session.ingest(final_snap);
    assert(fin.fetches.size() == 1 && ends(fin.fetches[0].resource.url, "/s15.ts"));
    assert(fin.complete && fin.end_list && !fin.live_snapshot);
    assert(session.is_complete() && session.complete);
    assert(fin.poll_delay_seconds == 0 && session.next_poll_delay_seconds() == 0);
    assert(fin.reload_url.empty() && session.reload_url.empty());
    rejects([&] { session.ingest(final_snap); }, "complete");

    // ---- Init dedupe across a fully slid window vs init change ----
    LiveSession media;
    auto m1 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:20\n#EXT-X-TARGETDURATION:4\n"
                   "#EXT-X-MAP:URI=\"init.mp4\"\ns20.m4s\ns21.m4s\n", base);
    LiveIngest m1r = media.ingest(m1);
    assert(m1r.fetches.size() == 3); // init, s20, s21
    assert(m1r.fetches[0].initialization && ends(m1r.fetches[0].resource.url, "/init.mp4"));
    assert(media.last_emitted_init && media.last_emitted_init->present &&
           ends(media.last_emitted_init->url, "/init.mp4"));
    assert(media.active_init && *media.active_init == *media.last_emitted_init);

    // Window slid past s21 entirely; same init: media only, init suppressed.
    auto m2 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:22\n#EXT-X-TARGETDURATION:4\n"
                   "#EXT-X-MAP:URI=\"init.mp4\"\ns22.m4s\ns23.m4s\n", base);
    LiveIngest m2r = media.ingest(m2);
    assert(m2r.fetches.size() == 2 && m2r.segments.size() == 2);
    assert(!m2r.fetches[0].initialization &&
           ends(m2r.fetches[0].resource.url, "/s22.m4s"));
    assert(media.next_poll_delay_seconds() == 4);

    // Init changes at the boundary: re-emitted before its first media.
    auto m3 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:24\n"
                   "#EXT-X-MAP:URI=\"init2.mp4\"\ns24.m4s\ns25.m4s\n", base);
    LiveIngest m3r = media.ingest(m3);
    assert(m3r.fetches.size() == 3);
    assert(m3r.fetches[0].initialization &&
           ends(m3r.fetches[0].resource.url, "/init2.mp4"));
    assert(ends(m3r.fetches[1].resource.url, "/s24.m4s"));
    assert(media.last_emitted_init && ends(media.last_emitted_init->url, "/init2.mp4"));

    // Same init URL but a new init key (rotation at the MAP): re-emitted.
    auto m4 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:26\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"ik1.key\",IV=0x1\n"
                   "#EXT-X-MAP:URI=\"enc-init.mp4\"\n"
                   "#EXT-X-KEY:METHOD=NONE\ns26.m4s\n", base);
    LiveIngest m4r = media.ingest(m4);
    assert(m4r.fetches.size() == 2 && m4r.fetches[0].initialization);
    assert(ends(m4r.fetches[0].key.uri, "/ik1.key") && m4r.fetches[0].iv[15] == 1);
    auto m5 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:27\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"ik2.key\",IV=0x2\n"
                   "#EXT-X-MAP:URI=\"enc-init.mp4\"\n"
                   "#EXT-X-KEY:METHOD=NONE\ns27.m4s\n#EXT-X-ENDLIST\n", base);
    LiveIngest m5r = media.ingest(m5);
    assert(m5r.fetches.size() == 2 && m5r.fetches[0].initialization);
    assert(ends(m5r.fetches[0].key.uri, "/ik2.key") && m5r.fetches[0].iv[15] == 2);
    assert(!m5r.fetches[1].encrypted());
    assert(m5r.complete && media.is_complete());

    // ---- Key rotation + sequence-derived IV continuity across reloads ----
    LiveSession keys;
    auto k1 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:100\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"k1.key\"\na.ts\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"k2.key\"\nb.ts\n", base);
    LiveIngest k1r = ingest_live_snapshot(keys, k1); // free-function form
    assert(k1r.fetches.size() == 2);
    assert(ends(k1r.fetches[0].key.uri, "/k1.key") &&
           k1r.fetches[0].sequence == 100 && k1r.fetches[0].iv[15] == 100);
    assert(ends(k1r.fetches[1].key.uri, "/k2.key") &&
           k1r.fetches[1].sequence == 101 && k1r.fetches[1].iv[15] == 101);

    // b.ts repeats under k2 (consistent overlap); c.ts rotates to k3 with
    // no explicit IV: IV must derive from its own sequence (102), proving
    // neither k1's nor k2's IV state leaks across the reload boundary.
    auto k2 = snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:101\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"k2.key\"\nb.ts\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"k3.key\"\nc.ts\n"
                   "#EXT-X-KEY:METHOD=AES-128,URI=\"k4.key\",IV=0xF\nd.ts\n"
                   "#EXT-X-ENDLIST\n", base);
    LiveIngest k2r = keys.ingest(k2);
    assert(k2r.fetches.size() == 2 && k2r.complete);
    assert(ends(k2r.fetches[0].key.uri, "/k3.key") &&
           k2r.fetches[0].sequence == 102 && k2r.fetches[0].iv[15] == 102);
    assert(ends(k2r.fetches[1].key.uri, "/k4.key") &&
           k2r.fetches[1].sequence == 103 && k2r.fetches[1].iv[15] == 15);

    // ---- Poll delay from snapshots: absent, zero, and oversized targets ----
    {
        LiveSession absent;
        absent.ingest(snap("#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\na.ts\n", base));
        assert(!absent.has_target_duration && absent.next_poll_delay_seconds() == 2);
        LiveSession zero;
        zero.ingest(snap("#EXTM3U\n#EXT-X-TARGETDURATION:0\na.ts\n", base));
        assert(zero.has_target_duration && zero.target_duration == 0 &&
               zero.next_poll_delay_seconds() == 2);
        LiveSession huge;
        huge.ingest(snap("#EXTM3U\n#EXT-X-TARGETDURATION:999\na.ts\n", base));
        assert(huge.next_poll_delay_seconds() == 30);
    }

    // ---- ManifestPlan overload + fail-closed encrypted init (no IV) ----
    {
        LiveSession via_manifest;
        ManifestPlan mp = plan_manifest(
            "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:5\na.ts\nb.ts\n", base, no_fetch);
        LiveIngest vr = via_manifest.ingest(mp);
        assert(vr.fetches.size() == 2 && !vr.complete);

        // Hand-built plan bypassing parse_hls: encrypted init, bare IV.
        ManifestPlan bogus{"hls", base, true, {}};
        bogus.complete = false;
        Segment seg;
        seg.media.url = base;
        seg.sequence = 7;
        seg.init = Resource{"https://cdn.example/live/init.mp4", {}};
        seg.init_key.uri = "https://cdn.example/live/k.key"; // no explicit IV
        bogus.segments = {seg};
        LiveSession guarded;
        rejects([&] { guarded.ingest(bogus); }, "explicit IV");
        assert(!guarded.started && guarded.snapshot_count == 0);

        // DASH snapshots are not live-session input.
        LiveSession dash_guard;
        Segment dash_seg;
        dash_seg.media.url = "https://cdn.example/x.m4s";
        ManifestPlan dash_plan{"dash", base, false, {dash_seg}};
        rejects([&] { dash_guard.ingest(dash_plan); }, "HLS");
    }

    std::cout << "media live session fixture checks passed\n";
}
'''


class MediaLiveSessionTests(unittest.TestCase):
    def test_header_with_zig(self):
        zig = shutil.which("zig")
        if not zig:
            self.skipTest("zig c++ is not available")
        with tempfile.TemporaryDirectory(prefix="mydm-media-live-session-") as tmp:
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
