"""Download pacing/trace policy: compile the pure headers and pin the hot-path
source invariants. The Windows transfer itself is covered by the EXE suites."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")

HARNESS = r"""
#include "download_tuning.h"
#include "download_trace.h"
#include <cassert>
#include <iostream>

using namespace download_tuning;

int main() {
    // H4 split gating: floor when the rate is unknown, seconds-of-work when
    // a per-worker rate is known, and at most one split per interval.
    assert(split_worthwhile(kMinSplitBytes, 0.0));
    assert(!split_worthwhile(kMinSplitBytes - 1, 0.0));
    assert(!split_worthwhile(300 * 1024, 100 * 1024.0));  // 400 KiB of work
    assert(split_worthwhile(500 * 1024, 100 * 1024.0));
    assert(split_allowed_now(1000, 0));
    assert(!split_allowed_now(1000, 500));
    assert(split_allowed_now(4000, 500));

    // H5 connection policy: captured jobs are capped, manual keep configure,
    // and the session step-down can only lower the result.
    assert(connection_ceiling(8, 0, true) == kCapturedConnectionCeiling);
    assert(connection_ceiling(8, 2, true) == 2);
    assert(connection_ceiling(3, 0, true) == 3);
    assert(connection_ceiling(8, 0, false) == 8);
    assert(connection_ceiling(8, 5, false) == 5);
    assert(step_down_ceiling(4) == 3);
    assert(step_down_ceiling(1) == 1);
    assert(connection_pressure_status(403));
    assert(connection_pressure_status(429));
    assert(connection_pressure_status(503));
    assert(!connection_pressure_status(404));

    // Phase 0 stall detection: maximal zero-byte runs >= 500 ms count once.
    using download_trace::Sample;
    assert(download_trace::stall_stats({}).stalls == 0);
    assert(download_trace::stall_stats({{0, 0}, {250, 10}, {500, 20}}).stalls == 0);
    auto one = download_trace::stall_stats({{0, 0}, {250, 0}, {500, 10}});
    assert(one.stalls == 1 && one.stalled_ms == 500);
    auto long_run = download_trace::stall_stats(
        {{0, 0}, {250, 0}, {500, 0}, {750, 0}, {1000, 5}});
    assert(long_run.stalls == 1 && long_run.stalled_ms == 1000);
    auto two = download_trace::stall_stats(
        {{0, 0}, {250, 5}, {750, 5}, {1000, 9}, {1500, 9}});
    assert(two.stalls == 2 && two.stalled_ms == 1250);

    // Summary arithmetic.
    assert(download_trace::percentile({}, 50) == 0);
    assert(download_trace::percentile({40, 10, 30, 20}, 50) == 20);
    assert(download_trace::percentile({40, 10, 30, 20}, 95) == 40);
    assert(download_trace::percentile({40, 10, 30, 20}, 100) == 40);
    assert(download_trace::average_speed(1000, 500) == 2000.0);
    assert(download_trace::average_speed(1000, 0) == 0.0);

    // Status classes carry no request detail.
    using download_trace::StatusClass;
    assert(download_trace::classify_status(204, 0) == StatusClass::s2xx);
    assert(download_trace::classify_status(403, 0) == StatusClass::s4xx);
    assert(download_trace::classify_status(503, 0) == StatusClass::s5xx);
    assert(download_trace::classify_status(0, 12002) == StatusClass::network);
    assert(download_trace::classify_status(0, 0) == StatusClass::none);
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class PureHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-download-tuning-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "tuning.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "tuning.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++20", "-O0", "-Wall", "-Wextra", "-Werror",
             "-I", str(ROOT / "native"), str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def test_pure_decisions(self):
        result = subprocess.run([str(self.exe)], capture_output=True,
                                text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


class SourceInvariantTests(unittest.TestCase):
    def test_trace_is_opt_in_and_bounded(self):
        self.assertIn('env(L"MYDM_DOWNLOAD_TRACE")', MAIN)
        self.assertIn("kMaxTraceBytes", MAIN)
        self.assertIn("MYDM_DOWNLOAD_TRACE_DIR", MAIN)
        # Sampled at 250 ms with a per-job summary.
        self.assertIn("std::chrono::milliseconds(250)", MAIN)
        self.assertIn('"summary job="', MAIN)
        self.assertIn("stall_stats(samples, 500)", MAIN)
        # No URL/header/cookie/token is ever put in a trace line.
        trace = MAIN[MAIN.index("struct JobTrace {"):MAIN.index("struct App {")]
        for forbidden in ("row.url", "headers", "cookie", "token", "Authorization"):
            self.assertNotIn(forbidden, trace)

    def test_group_commit_captures_cursor_before_flush(self):
        transfer = MAIN[MAIN.index("SegmentResult transfer_segment("):]
        transfer = transfer[:transfer.index("void run_download_once(")]
        checkpoint = transfer[transfer.index("auto checkpoint = [&]"):
                              transfer.index("// Reload on each attempt")]
        self.assertLess(checkpoint.index("const long long cursor = part.current;"),
                        checkpoint.index("FlushFileBuffers(file.h)"))
        self.assertIn("db.checkpoint(row.id, part.index, cursor)", checkpoint)
        self.assertIn("download_tuning::kGroupFlushIntervalMs", checkpoint)
        # A skipped flush persists nothing.
        self.assertIn("if (!flushed) return true;", checkpoint)
        # Pause/handoff and finish force a flush.
        self.assertIn("checkpoint(true)", transfer)
        self.assertIn("cb.finish_segment", transfer)

    def test_writes_are_coalesced(self):
        transfer = MAIN[MAIN.index("SegmentResult transfer_segment("):]
        transfer = transfer[:transfer.index("void run_download_once(")]
        self.assertIn("download_tuning::kWriteCoalesceBytes", transfer)
        self.assertIn("write_pending_locked", transfer)
        self.assertIn("flush_pending", transfer)
        # One seek+write for a whole coalesced block, not per network chunk.
        self.assertEqual(transfer.count("SetFilePointerEx(file.h"), 1)
        self.assertEqual(transfer.count("WriteFile(file.h"), 1)

    def test_split_and_connection_policy(self):
        segmented = MAIN[MAIN.index("bool try_segmented("):]
        segmented = segmented[:segmented.index("std::wstring resolve_url(")]
        self.assertIn("download_tuning::split_worthwhile(", segmented)
        self.assertIn("download_tuning::split_allowed_now(", segmented)
        self.assertIn("download_tuning::connection_ceiling(", segmented)
        self.assertIn("app->adaptive_host_limit(", segmented)

    def test_progress_aware_connect_retry(self):
        run = MAIN[MAIN.index("void run_download(App* app"):]
        run = run[:run.index("void download(App* app")]
        progressed = run.index("if (row.done > before.done)")
        backoff = run.index("connect_backoff_ms(attempt - 1)")
        self.assertLess(progressed, backoff)
        branch = run[progressed:backoff]
        self.assertIn("continue;", branch)
        self.assertIn("kProgressReconnects", branch)

    def test_ui_updates_are_coalesced(self):
        app = MAIN[MAIN.index("struct App {"):]
        post = app[app.index("void post_updated("):]
        post = post[:post.index("std::vector<Store::QueueInfo> queues;")]
        self.assertIn("download_tuning::kUiUpdateCoalesceMs", post)
        self.assertIn("PostMessageW(window, WM_UPDATED", post)


if __name__ == "__main__":
    unittest.main()
