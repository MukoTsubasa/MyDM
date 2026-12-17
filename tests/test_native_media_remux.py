"""Executable tests for native/remux.h plus the SegmentBase executor audit.

remux.h is a pure planner mirroring core/media.py:325-335 (ffmpeg remux of a
.ts assembly to .mp4, keeping the .ts on any failure) and the DRM refusal
patterns at core/media.py:247-254. It spawns nothing: the Python tests below
compile small zig fixtures that assert the decision matrix, the exact ffmpeg
argv, collision-safe output naming, result classification, and the DRM
pattern positives/negatives, and that the header contains no process-spawn
call outside comments.

SegmentBase audit (vs native/media_parity.h): planned SegmentBase items are
already expressed in the AssemblyPlan.fetches shape the existing main.cpp
executor consumes unchanged in run_media_job (per-item range_header fetch +
valid_range_response check + optional decrypt, merged in fetch order):
separate-file init (whole-resource, no Range), single-file shared-resource
init (sourceURL resolving to the media/manifest resource, byte ranges on
both), indexRange slicing (index bytes are never a fetch; media ranges are
already resolved past/around the index), and shared SegmentList init. The
fixture simulates that executor consumption (range_header /
valid_range_response / initialization order) over build_assembly_plan()
output and asserts exact fetch order and ranges. No media_parity.h change
was needed for executor readiness; see the audit notes in the fixture.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]

REMUX_CPP = r'''
#include "remux.h"
#include <cassert>
#include <iostream>
#include <set>
#include <string>
#include <vector>
using namespace remux;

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
    std::cerr << "expected remux error containing: " << match << "\n";
    assert(false && "expected an explicit remux error");
}

int main() {
    const std::string ff = "ffmpeg";
    const std::string ts = "C:\\out\\movie.ts";

    // ---- Decision matrix ---------------------------------------------------
    assert(plan_remux(ts, ff).needed && plan_remux(ts, ff).timeout_ms == 600000);
    assert(plan_remux("C:\\out\\MOVIE.TS", ff).needed);
    assert(plan_remux("C:\\out\\movie.Ts", ff).output == "C:\\out\\movie.mp4");
    for (const std::string& missing : {std::string(""), std::string("  ")}) {
        auto no_ff = plan_remux(ts, missing);
        assert(!no_ff.needed && !no_ff.rejected &&
               no_ff.reason == "ffmpeg-unavailable" &&
               no_ff.warning.find("keeping .ts") != std::string::npos &&
               no_ff.argv.empty() && no_ff.output.empty());
    }
    for (const std::string& other :
         {std::string("C:\\out\\movie.mp4"), std::string("C:\\out\\movie.mkv"),
          std::string("C:\\out\\movie.m4s"), std::string("C:\\out\\movie"),
          std::string("C:\\out\\movie.ts.mp4"), std::string("C:\\out.d\\movie")}) {
        for (const std::string& prog : {ff, std::string("")}) {
            auto keep = plan_remux(other, prog);
            assert(!keep.needed && !keep.rejected &&
                   keep.reason == "not-ts-container" && keep.warning.empty() &&
                   keep.argv.empty() && keep.output.empty());
        }
    }
    auto empty = plan_remux("", ff);
    assert(empty.rejected && empty.reason == "empty-input");
    auto dotfile = plan_remux("C:\\out\\.ts", ff);
    assert(dotfile.rejected && dotfile.reason == "invalid-input-name");
    rejects([] { replace_extension("C:\\out\\.ts", ".mp4"); }, "no replaceable");
    rejects([] { replace_extension("C:\\out\\movie", ".mp4"); }, "no replaceable");
    assert(replace_extension("C:\\out\\movie.test.ts", ".mp4") ==
           "C:\\out\\movie.test.mp4");
    assert(extension_of("C:\\out.d\\movie").empty());
    assert(extension_of("C:\\out\\MOVIE.TS") == ".ts");

    // ---- argv exactness: [ffmpeg, -y, -loglevel, error, -i, in,
    //      -c, copy, -bsf:a, aac_adtstoasc, out] (core/media.py:329-331)
    auto plan = plan_remux(ts, ff);
    const std::vector<std::string> expected = {
        ff, "-y", "-loglevel", "error", "-i", ts,
        "-c", "copy", "-bsf:a", "aac_adtstoasc", "C:\\out\\movie.mp4"};
    assert(plan.argv == expected && plan.argv.size() == 11);

    auto argv = build_ffmpeg_argv("C:\\Program Files\\ffmpeg\\bin\\ffmpeg.exe",
                                  "C:\\out\\my movie.ts", "C:\\out\\my movie.mp4");
    assert((argv == std::vector<std::string>{
        "C:\\Program Files\\ffmpeg\\bin\\ffmpeg.exe", "-y", "-loglevel",
        "error", "-i", "C:\\out\\my movie.ts", "-c", "copy", "-bsf:a",
        "aac_adtstoasc", "C:\\out\\my movie.mp4"}));

    // ---- in == out is rejected under separator/case/dot normalization ----
    assert(same_path("C:\\out\\movie.ts", "c:/out/movie.ts"));
    assert(same_path("C:\\out\\.\\movie.ts", "C:\\out\\movie.ts"));
    assert(same_path("C:\\out\\sub\\..\\movie.ts", "C:\\out\\movie.ts"));
    assert(!same_path("C:\\out\\movie.ts", "C:\\out\\movie.mp4"));
    assert(!same_path("C:\\out\\movie.ts", "D:\\out\\movie.ts"));
    rejects([&] { build_ffmpeg_argv(ff, ts, "c:/out/movie.ts"); }, "identical");
    rejects([&] { build_ffmpeg_argv(ff, ts, ts); }, "identical");
    rejects([&] { build_ffmpeg_argv("", ts, "C:\\out\\o.mp4"); }, "empty");
    rejects([&] { build_ffmpeg_argv(ff, "", "C:\\out\\o.mp4"); }, "non-empty");

    // ---- Shell metacharacters are inert argv elements; '"' / controls ----
    // ---- are rejected fail-closed (no shell is ever involved). -----------
    auto amp = plan_remux("C:\\out\\my & video | cut.ts", ff);
    assert(amp.needed && amp.argv[5] == "C:\\out\\my & video | cut.ts" &&
           amp.output == "C:\\out\\my & video | cut.mp4");
    std::string cmd = join_command_line(amp.argv);
    assert(cmd.find("\"C:\\out\\my & video | cut.ts\"") != std::string::npos);
    assert(cmd.find("\"C:\\out\\my & video | cut.mp4\"") != std::string::npos);
    auto quoted = plan_remux("C:\\out\\bad\"name.ts", ff);
    assert(quoted.rejected && quoted.reason == "unsafe-path" &&
           !quoted.needed && quoted.argv.empty());
    assert(plan_remux(std::string("C:\\out\\bad\nname.ts"), ff).rejected);
    rejects([&] { build_ffmpeg_argv(ff, "C:\\out\\bad\"x.ts", "C:\\out\\o.mp4"); },
            "quote or control");

    // ---- CreateProcessW quoting rules -------------------------------------
    assert(quote_command_line_arg("plain") == "plain");
    assert(quote_command_line_arg("") == "\"\"");
    assert(quote_command_line_arg("a b") == "\"a b\"");
    // No space/quote/tab: returned unquoted, trailing backslash untouched.
    assert(quote_command_line_arg("C:\\dir\\") == "C:\\dir\\");
    // Quoted form doubles a trailing backslash before the closing quote.
    assert(quote_command_line_arg("a b\\") == "\"a b\\\\\"");
    assert(quote_command_line_arg("a\"b") == "\"a\\\"b\"");
    assert(join_command_line({"ffmpeg", "-y", "two words"}) ==
           "ffmpeg -y \"two words\"");

    // ---- Collision naming: numbered suffix, never the input ---------------
    std::set<std::string> taken = {"C:\\out\\movie.mp4",
                                   "C:\\out\\movie (1).mp4"};
    auto exists = [&](const std::string& p) { return taken.count(p) != 0; };
    assert(unique_output_path("C:\\out\\movie.mp4", ts, exists) ==
           "C:\\out\\movie (2).mp4");
    auto collided = plan_remux(ts, ff, exists);
    assert(collided.needed && collided.output == "C:\\out\\movie (2).mp4" &&
           collided.argv.back() == "C:\\out\\movie (2).mp4" &&
           !same_path(collided.output, ts));
    // Candidate identical to the input is skipped even with no fs knowledge.
    assert(unique_output_path("a\\x.mp4", "a/x.mp4") == "a\\x (1).mp4");
    assert(unique_output_path("a\\x.mp4", "a\\y.ts") == "a\\x.mp4");
    rejects([&] {
        unique_output_path("a\\x.mp4", "a\\y.ts",
                           [](const std::string&) { return true; });
    }, "no free output name");

    // ---- Result classification ----------------------------------------------
    Attempt ok; ok.spawned = true; ok.has_exit_code = true; ok.exit_code = 0;
    ok.output_exists = true; ok.output_size = 12345;
    auto done = classify_remux_result(plan, ok);
    assert(done.remuxed && !done.keep_original &&
           done.final_path == plan.output && done.reason == "exit-0-verified" &&
           done.warning.empty());

    auto kept = [&](const Attempt& a, const std::string& reason) {
        auto r = classify_remux_result(plan, a);
        assert(!r.remuxed && r.keep_original && r.final_path == ts &&
               r.reason == reason && !r.warning.empty());
        return r;
    };
    Attempt t = ok; t.timed_out = true; kept(t, "timeout");
    Attempt ns = ok; ns.spawned = false; kept(ns, "spawn-failed");
    Attempt nz = ok; nz.exit_code = 1; kept(nz, "nonzero-exit");
    Attempt ne = ok; ne.has_exit_code = false; kept(ne, "nonzero-exit");
    Attempt mo = ok; mo.output_exists = false; mo.output_size = 0;
    kept(mo, "missing-output");
    Attempt eo = ok; eo.output_size = 0; kept(eo, "empty-output");

    // Not-needed and rejected plans classify as keep-original echoes.
    auto no_ff = plan_remux(ts, "");
    auto r1 = classify_remux_result(no_ff, ok);
    assert(!r1.remuxed && r1.keep_original && r1.final_path == ts &&
           r1.reason == "remux-not-needed" && r1.warning == no_ff.warning);
    auto bad = plan_remux("C:\\out\\bad\"name.ts", ff);
    auto r2 = classify_remux_result(bad, ok);
    assert(r2.reason == "plan-rejected" && r2.keep_original &&
           r2.final_path == bad.input && !r2.warning.empty());

    std::cout << "remux fixture checks passed\n";
}
'''

DRM_CPP = r'''
#include "remux.h"
#include <cassert>
#include <iostream>
#include <string>
using namespace remux;

template <typename Fn>
void rejects_drm(Fn fn) {
    try { fn(); }
    catch (const Error& error) {
        assert(std::string(error.what()) ==
               "This stream is DRM-protected and cannot be downloaded.");
        return;
    }
    assert(false && "expected DRM refusal");
}

int main() {
    // ---- Positives: the five Python patterns (core/media.py:248-252) -----
    struct Case { const char* text; const char* name; };
    const Case positives[] = {
        {"#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://key/1\"", "skd"},
        {"license skd://abc", "skd"},
        {"SKD://ABC", "skd"},
        {"urn:uuid:com.apple.streamingkeydelivery/1", "fairplay-keydelivery"},
        {"_COM.APPLE.STREAMINGKEYDELIVERY_", "fairplay-keydelivery"},
        {"<ContentProtection schemeIdUri=\"urn:uuid:com.microsoft.playready\"/>",
         "playready"},
        {"com.microsoft.playready.x", "playready"},
        {"urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed", "widevine-uuid"},
        {"URN:UUID:EDEF8BA9-79D6", "widevine-uuid"},
        {"#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"k\"", "hls-key-method"},
        {"#ext-x-key:method=sample-aes,uri=\"k\"", "hls-key-method"},
        {"#EXT-X-KEY:METHOD=WIDEVINE", "hls-key-method"},
        {"#EXT-X-KEY:METHOD=,URI=\"k\"", "hls-key-method"},
    };
    for (const Case& c : positives) {
        assert(has_drm_pattern(c.text));
        auto name = drm_pattern_name(c.text);
        assert(name.has_value() && *name == c.name);
    }

    // ---- Negatives ---------------------------------------------------------
    const char* negatives[] = {
        "#EXT-X-KEY:METHOD=NONE",
        "#EXT-X-KEY:METHOD=AES-128,URI=\"key\",IV=0x1",
        "#ext-x-key:method=aes-128,uri=\"key\"",
        // Python prefix semantics: values merely starting with NONE /
        // AES-128 do not trip the (?!NONE|AES-128) lookahead pattern.
        "#EXT-X-KEY:METHOD=NONEXYZ",
        "#EXT-X-KEY:METHOD=AES-128XYZ",
        "#EXT-X-KEY:URI=\"key\"",          // no METHOD= at all
        "plain segment segment1.ts",
        "a widevine-flavoured comment",    // bare words are not patterns
        "playready fairplay mentions",     // bare words are not patterns
        "edef8ba9 without the urn prefix", // needs urn:uuid:edef8ba9
        "skd: missing slashes",
        "",
    };
    for (const char* text : negatives) {
        assert(!has_drm_pattern(text));
        assert(!drm_pattern_name(text).has_value());
    }

    // ---- Line-level manifest scan + exact Python refusal message ---------
    const std::string manifest =
        "#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
        "#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://k\"\nseg1.ts\n";
    assert(manifest_has_drm(manifest));
    rejects_drm([&] { refuse_if_drm(manifest); });
    const std::string clear =
        "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"key\"\nseg1.ts\n";
    assert(!manifest_has_drm(clear));
    refuse_if_drm(clear); // must not throw

    std::cout << "drm fixture checks passed\n";
}
'''

SEGMENTBASE_CPP = r'''
#include "media_parity.h"
#include "remux.h"
#include <cassert>
#include <iostream>
#include <string>
#include <utility>
using namespace media_parity;

static auto no_fetch = [](const std::string&) -> std::pair<std::string, std::string> {
    assert(false && "no variant fetch expected");
    return {};
};

// Simulate exactly what main.cpp's executor does per fetch item
// (run_media_job: range_header(item.resource) -> fetch_bytes_app ->
// valid_range_response, decrypt iff item.encrypted(), append in order):
// build a signature "I:url#range;M<seq>:url#range;..." and verify every
// item's response validation against a synthetic full-resource body.
static std::string execute_signature(const AssemblyPlan& plan) {
    std::string sig;
    for (const AssemblyItem& item : plan.fetches) {
        assert(!item.encrypted()); // all cases here are clear (DRM rejected earlier)
        const Resource& r = item.resource;
        if (r.range.present) {
            std::string cr = "bytes " + std::to_string(r.range.offset) + "-" +
                std::to_string(r.range.offset + r.range.length - 1) + "/100000";
            assert(valid_range_response(r, 206, cr, r.range.length));
            assert(!valid_range_response(r, 200, "", r.range.length));
        } else {
            assert(valid_range_response(r, 200, "", 4242));
            assert(!valid_range_response(r, 206, "bytes 0-1/4242", 2));
        }
        sig += item.initialization ? "I:" : ("M" + std::to_string(item.sequence) + ":");
        sig += r.url;
        sig += "#";
        sig += r.range.present ? range_header(r) : std::string("(whole)");
        sig += ";";
    }
    return sig;
}

template <typename Fn>
void rejects(Fn fn, const std::string& match) {
    try { fn(); }
    catch (const Error& error) {
        assert(std::string(error.what()).find(match) != std::string::npos);
        return;
    }
    assert(false && "expected planner error");
}

int main() {
    const std::string base = "https://cdn.example/live/manifest.mpd";

    // ---- Shared-resource SegmentList init: one init fetch, then media ----
    auto shared_list = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"10\">"
        "<SegmentList><Initialization sourceURL=\"shared.mp4\" range=\"0-9\"/>"
        "<SegmentURL media=\"shared.mp4\" mediaRange=\"10-19\"/>"
        "<SegmentURL media=\"shared.mp4\" mediaRange=\"20-29\"/>"
        "</SegmentList></Representation></AdaptationSet></Period></MPD>",
        base, no_fetch);
    // SegmentList segments carry sequence 0 (see DashLiveSession notes in
    // media_parity.h); the static executor orders by fetch index, so the
    // in-order fetch signature below is what it consumes.
    assert(execute_signature(shared_list) ==
           "I:https://cdn.example/live/shared.mp4#bytes=0-9;"
           "M0:https://cdn.example/live/shared.mp4#bytes=10-19;"
           "M0:https://cdn.example/live/shared.mp4#bytes=20-29;");

    // ---- Single-file SegmentBase, shared resource (init range + media) ---
    auto single = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"10\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"movie.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S t=\"0\" d=\"100\" r=\"1\"/><S d=\"50\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base, no_fetch);
    assert(single.kind == "dash" && single.complete && single.fetches.size() == 4);
    assert(execute_signature(single) ==
           "I:https://cdn.example/live/movie.mp4#bytes=0-99;"
           "M0:https://cdn.example/live/movie.mp4#bytes=110-209;"
           "M1:https://cdn.example/live/movie.mp4#bytes=210-309;"
           "M2:https://cdn.example/live/movie.mp4#bytes=310-359;");

    // ---- Single-file SegmentBase: sourceURL == the manifest URL itself ---
    // (no BaseURL chain; the MPD resource is the media resource, sliced by
    // byte ranges). Init and media fetches share the manifest URL.
    auto manifest_media = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"manifest.mpd\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base, no_fetch);
    assert(manifest_media.fetches.size() == 2 &&
           manifest_media.fetches[0].resource.url == base &&
           manifest_media.fetches[1].resource.url == base);
    assert(execute_signature(manifest_media) ==
           "I:https://cdn.example/live/manifest.mpd#bytes=0-99;"
           "M0:https://cdn.example/live/manifest.mpd#bytes=110-119;");

    // ---- Separate init resource: whole-file init (no Range) first --------
    auto separate = build_assembly_plan(
        "<MPD><BaseURL>assets/</BaseURL><Period><AdaptationSet>"
        "<BaseURL>video/</BaseURL>"
        "<Representation id=\"v\" bandwidth=\"10\"><BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S t=\"0\" d=\"100\" r=\"1\"/><S d=\"50\"/>"
        "</SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base, no_fetch);
    assert(separate.fetches.size() == 4);
    assert(execute_signature(separate) ==
           "I:https://cdn.example/live/assets/video/init.mp4#(whole);"
           "M0:https://cdn.example/live/assets/video/media.mp4#bytes=100-199;"
           "M1:https://cdn.example/live/assets/video/media.mp4#bytes=200-299;"
           "M2:https://cdn.example/live/assets/video/media.mp4#bytes=300-349;");

    // ---- indexRange slicing variants ---------------------------------------
    // (a) indexRange carried on Initialization, index at media offset 0.
    auto init_index = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL><SegmentBase>"
        "<Initialization sourceURL=\"init.mp4\" indexRange=\"0-9\"/>"
        "<SegmentTimeline><S d=\"5\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base, no_fetch);
    assert(execute_signature(init_index) ==
           "I:https://cdn.example/live/init.mp4#(whole);"
           "M0:https://cdn.example/live/media.mp4#bytes=10-14;");

    // (b) Separate-file, index not at 0, explicit first range anchored
    //     exactly at indexRange end ([styp][sidx 16-99][media 100-...]).
    auto anchored = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<BaseURL>media.mp4</BaseURL>"
        "<SegmentBase indexRange=\"16-99\">"
        "<Initialization sourceURL=\"init.mp4\"/>"
        "<SegmentTimeline><S d=\"100\" range=\"100-199\"/>"
        "<S d=\"50\" mediaRange=\"200-249\"/></SegmentTimeline>"
        "</SegmentBase></Representation></AdaptationSet></Period></MPD>",
        base, no_fetch);
    assert(execute_signature(anchored) ==
           "I:https://cdn.example/live/init.mp4#(whole);"
           "M0:https://cdn.example/live/media.mp4#bytes=100-199;"
           "M1:https://cdn.example/live/media.mp4#bytes=200-249;");

    // (c) indexRange NOT adjacent to the init range: the implicit cursor
    //     starts right after init; the later index is not a fetch and media
    //     before it is sliced contiguously (index bytes never fetched).
    auto index_after = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"200-209\">"
        "<Initialization sourceURL=\"movie.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base, no_fetch);
    assert(execute_signature(index_after) ==
           "I:https://cdn.example/live/movie.mp4#bytes=0-99;"
           "M0:https://cdn.example/live/movie.mp4#bytes=100-109;");

    // (d) No Initialization element: index at 0 skipped, single media fetch.
    auto no_init = build_assembly_plan(
        "<MPD><Period><AdaptationSet><Representation id=\"v\" bandwidth=\"5\">"
        "<BaseURL>movie.mp4</BaseURL>"
        "<SegmentBase indexRange=\"0-9\">"
        "<SegmentTimeline><S d=\"5\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base, no_fetch);
    assert(no_init.fetches.size() == 1 && !no_init.fetches[0].initialization);
    assert(execute_signature(no_init) ==
           "M0:https://cdn.example/live/movie.mp4#bytes=10-14;");

    // ---- Audit boundary: dynamic SegmentBase remains fail-closed ---------
    rejects([&] { build_dash_live_plan(
        "<MPD type=\"dynamic\" minimumUpdatePeriod=\"PT5S\"><Period>"
        "<AdaptationSet><Representation id=\"v\" bandwidth=\"1\">"
        "<SegmentBase indexRange=\"100-109\">"
        "<Initialization sourceURL=\"m.mp4\" range=\"0-99\"/>"
        "<SegmentTimeline><S d=\"10\"/></SegmentTimeline></SegmentBase>"
        "</Representation></AdaptationSet></Period></MPD>", base); },
        "dynamic DASH SegmentBase");

    std::cout << "segmentbase executor-readiness fixture checks passed\n";
}
'''


def _compile_and_run(cpp: str, marker: str, tmp_prefix: str) -> None:
    zig = shutil.which("zig")
    if not zig:
        raise unittest.SkipTest("zig c++ is not available")
    with tempfile.TemporaryDirectory(prefix=tmp_prefix) as tmp:
        src = pathlib.Path(tmp, "test.cpp")
        exe = pathlib.Path(tmp, "test.exe")
        src.write_text(cpp, encoding="utf-8")
        compiled = subprocess.run(
            [zig, "c++", "-std=c++20", "-O0", "-Wall", "-Wextra", "-Werror",
             "-I", str(ROOT / "native"), str(src), "-o", str(exe)],
            capture_output=True, text=True, timeout=120,
        )
        if compiled.returncode != 0:
            raise AssertionError(compiled.stderr)
        result = subprocess.run(
            [str(exe)], capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            raise AssertionError(result.stderr)
        if marker not in result.stdout:
            raise AssertionError(
                f"marker {marker!r} missing from fixture output: {result.stdout!r}")


class NativeMediaRemuxTests(unittest.TestCase):
    def test_remux_planning_and_classification_with_zig(self):
        _compile_and_run(REMUX_CPP, "remux fixture checks passed",
                         "mydm-media-remux-")

    def test_drm_refusal_patterns_with_zig(self):
        _compile_and_run(DRM_CPP, "drm fixture checks passed",
                         "mydm-media-remux-drm-")

    def test_segmentbase_executor_readiness_with_zig(self):
        _compile_and_run(SEGMENTBASE_CPP,
                         "segmentbase executor-readiness fixture checks passed",
                         "mydm-media-remux-segmentbase-")

    def test_header_is_pure_planning_no_process_spawn(self):
        # Outside comments, remux.h must not spawn processes or touch the
        # filesystem: execution belongs to the next-wave main.cpp wiring.
        text = (ROOT / "native" / "remux.h").read_text(encoding="utf-8")
        code_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("//"):
                continue
            code_lines.append(line.split("//", 1)[0])
        code = "\n".join(code_lines)
        for token in ("CreateProcess", "ShellExecute", "system(", "popen",
                      "_spawn", "execv", "fork(", "std::filesystem", "fopen"):
            self.assertNotIn(token, code, token)
        # The documented execution contract still names the mechanism.
        self.assertIn("CreateProcessW", text)
        self.assertIn("join_command_line", text)


if __name__ == "__main__":
    unittest.main()
