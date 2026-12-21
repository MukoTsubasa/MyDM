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
#include "host_profile.h"
#include <cassert>
#include <iostream>

using namespace download_tuning;

int main() {
    // H4 split gating: an idle helper takes any tail above the floor; the
    // seconds-of-work rule only applies when every worker is busy.
    assert(split_worthwhile(kMinSplitBytes, 0.0));
    assert(!split_worthwhile(kMinSplitBytes - 1, 0.0));
    assert(split_worthwhile(300 * 1024, 100 * 1024.0, true));
    assert(!split_worthwhile(300 * 1024, 300 * 1024.0, false)); // worth 450 KiB
    assert(split_worthwhile(500 * 1024, 100 * 1024.0, false));
    assert(split_allowed_now(1000, 0));
    assert(!split_allowed_now(1000, 100));
    assert(split_allowed_now(2000, 500));

    // H5 connection policy: the user/host-rule count wins; only a session
    // step-down can lower it. There is no captured-jobs default cap.
    assert(connection_ceiling(8, 0) == 8);
    assert(connection_ceiling(8, 2) == 2);
    assert(connection_ceiling(3, 0) == 3);

    // P1 time-bounded drain.
    assert(!should_drain(0, 10000));
    assert(should_drain(kWriteCoalesceBytes, 0));
    assert(!should_drain(1024, kWriteDrainMs - 1));
    assert(should_drain(1024, kWriteDrainMs));

    // P2 group-commit decision and epoch guard.
    assert(group_commit_due(1000, 0));
    assert(!group_commit_due(1000, 999));
    assert(group_commit_due(3000, 1000));
    assert(snapshot_still_current(7, 7));
    assert(!snapshot_still_current(7, 8));

    // H5 pressure classification and step down/up rules.
    assert(classify_pressure(403, false, true, 0) == PressureKind::expiry_403);
    assert(classify_pressure(403, true, false, 0) == PressureKind::busy_403);
    // A busy 410-family refusal is the same connection pressure as a 403;
    // an expiry-class one is not pressure.
    assert(classify_pressure(410, true, false, 0) == PressureKind::busy_403);
    assert(classify_pressure(410, false, true, 0) == PressureKind::expiry_403);
    assert(classify_pressure(429, false, false, 0) == PressureKind::rate_limit_429);
    assert(classify_pressure(503, false, false, 0) == PressureKind::unavailable_503);
    assert(classify_pressure(509, false, false, 0) == PressureKind::overload_509);
    assert(classify_pressure(0, false, false, 12002) == PressureKind::transport);
    assert(classify_pressure(404, false, false, 0) == PressureKind::none);

    // A1 whole-download stall clock: quiet is measured from the later of the
    // run start and the last received byte.
    {
        DownloadClock clock;
        assert(clock.quiet_for_ms(5000) == 0); // no run yet
        clock.start_run(1000);
        assert(clock.quiet_for_ms(1000) == 0);
        assert(!clock.stalled(1000 + kStallMs - 1));
        assert(clock.stalled(1000 + kStallMs));
        clock.on_data(2000);
        assert(clock.has_data());
        assert(!clock.stalled(2000 + kStallMs - 1));
        assert(clock.stalled(2000 + kStallMs));
        assert(clock.quiet_for_ms(2000 + kStallMs) == kStallMs);
        clock.start_run(9000); // a new run discards the old data stamp
        assert(!clock.has_data());
        assert(clock.quiet_for_ms(9000) == 0);
    }

    // A2 refusal matrix: status alone never decides expiry.
    {
        auto refusal = [](int status, bool retry_after, bool stalled,
                          bool reading, bool data, bool login = true,
                          bool media = false) {
            return classify_refusal(RefusalInput{
                status, retry_after, stalled, reading, data, login, media});
        };
        // Not stalled, or another worker reading: always busy.
        assert(refusal(403, false, false, false, true) == RefusalAction::wait_busy);
        assert(refusal(403, false, false, true, true) == RefusalAction::wait_busy);
        assert(refusal(403, false, true, true, true) == RefusalAction::wait_busy);
        // Retry-After always means busy, even when stalled and alone.
        assert(refusal(403, true, true, false, true) == RefusalAction::wait_busy);
        // Stalled and alone: expiry only when the job ever had data (or is
        // a captured job, which the caller folds into `data`).
        assert(refusal(403, false, true, false, true) == RefusalAction::expired);
        assert(refusal(403, false, true, false, false) == RefusalAction::invalid_response);
        assert(refusal(410, false, true, false, true) == RefusalAction::expired);
        assert(refusal(419, false, true, false, true) == RefusalAction::expired);
        assert(refusal(440, false, true, false, true) == RefusalAction::expired);
        assert(refusal(498, false, true, false, true) == RefusalAction::expired);
        // 401: a login challenge keeps AUTH_REQUIRED; any other challenge is
        // a refusal.
        assert(refusal(401, false, true, false, true, true) == RefusalAction::none);
        assert(refusal(401, false, true, false, true, false) == RefusalAction::expired);
        // HLS/DASH segment 404 counts as a refusal; a normal 404 does not.
        assert(refusal(404, false, true, false, true, true, true) == RefusalAction::expired);
        assert(refusal(404, false, true, false, true, true, false) == RefusalAction::none);
        // 5xx/408/413/425/429 are busy with the no-data budget.
        for (int status : {408, 413, 425, 429, 500, 503, 509})
            assert(refusal(status, false, true, false, false) == RefusalAction::wait_busy);
        assert(!busy_budget_exhausted(kBusyNoDataBudgetMs - 1));
        assert(busy_budget_exhausted(kBusyNoDataBudgetMs));
        assert(login_challenge_scheme(L"Basic realm=\"x\""));
        assert(login_challenge_scheme(L" ntlm "));
        assert(login_challenge_scheme(L"Negotiate"));
        assert(!login_challenge_scheme(L"Bearer realm=\"x\""));
        assert(!login_challenge_scheme(L""));
    }

    // A3 backoff: 1, 2, 4, 8, 10 s, then 10 s; <=25% jitter; Retry-After
    // capped at five minutes.
    assert(refusal_backoff_ms(0, 0.0) == 1000);
    assert(refusal_backoff_ms(1, 0.0) == 2000);
    assert(refusal_backoff_ms(2, 0.0) == 4000);
    assert(refusal_backoff_ms(3, 0.0) == 8000);
    assert(refusal_backoff_ms(4, 0.0) == 10000);
    assert(refusal_backoff_ms(99, 0.0) == 10000);
    assert(refusal_backoff_ms(0, 1.0) == 1250);
    assert(refusal_backoff_ms(4, 1.0) == 12500);
    assert(refusal_backoff_ms(0, -1.0) == 1000);
    assert(refusal_backoff_ms(0, 2.0) == 1250);
    assert(refusal_backoff_ms(0, 0.0, 2) == 2000);
    assert(refusal_backoff_ms(0, 0.0, 1) == 1000);
    assert(refusal_backoff_ms(0, 0.0, 9999) == 300000);
    assert(wait_seconds_remaining(5000, 4000) == 1);
    assert(wait_seconds_remaining(5000, 5000) == 0);

    // C1 refresh gate: the first refresh is always allowed; afterwards both
    // real progress and the minimum interval are required. A clock that goes
    // backwards never unlocks a refresh.
    {
        RefreshGate gate;
        assert(refresh_allowed(gate, 1000, 5000));
        note_refresh(gate, 1000, 5000);
        assert(!refresh_allowed(gate, 1000, 5000 + kRefreshMinIntervalMs));
        assert(!refresh_allowed(gate, 999, 5000 + kRefreshMinIntervalMs));
        assert(!refresh_allowed(gate, 1001, 5000 + kRefreshMinIntervalMs - 1));
        assert(refresh_allowed(gate, 1001, 5000 + kRefreshMinIntervalMs));
        note_refresh(gate, 1001, 5000 + kRefreshMinIntervalMs);
        assert(!refresh_allowed(gate, 1002, 4000)); // clock went backwards
        assert(refresh_allowed(gate, 1002, 5000 + 2 * kRefreshMinIntervalMs));
    }

    {
        HostPressure host;
        // One connection can never be "too many".
        assert(apply_connection_event(host, 8, 1, PressureKind::rate_limit_429,
                                      1000) == 8);
        // Expiry/hotlink 403 is not pressure.
        assert(apply_connection_event(host, 8, 8, PressureKind::expiry_403,
                                      2000) == 8);
        // A real 429 steps down one level.
        assert(apply_connection_event(host, 8, 8, PressureKind::rate_limit_429,
                                      3000) == 7);
        // Cooldown blocks another step.
        assert(apply_connection_event(host, 8, 8, PressureKind::unavailable_503,
                                      4000) == 7);
        // Transport errors need three in the window.
        HostPressure transport;
        assert(apply_connection_event(transport, 8, 8, PressureKind::transport,
                                      1000) == 8);
        assert(apply_connection_event(transport, 8, 8, PressureKind::transport,
                                      2000) == 8);
        assert(apply_connection_event(transport, 8, 8, PressureKind::transport,
                                      3000) == 7);
        // Recovery steps up one level after a quiet period.
        HostPressure recover;
        recover.configured = 8;
        recover.ceiling = 4;
        recover.last_event = 1000;
        recover.last_step = 1000;
        recover.window_start = 1000;
        assert(apply_connection_event(recover, 8, 0, PressureKind::none,
                                      1000 + kRecoveryStableMs) == 5);
    }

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

    // Learned host profile: tri-state merge, EWMA, TTL, cap, roundtrip.
    using namespace host_profile;
    Facts facts;
    facts.needs_referer = Tri::unknown;
    facts = infer_necessity(facts, {{true, true, false, false, true}});
    assert(facts.needs_referer == Tri::yes);
    facts.needs_referer = merge(facts.needs_referer, Tri::unknown);
    assert(facts.needs_referer == Tri::yes);
    assert(ewma(0.0, 1000.0) == 1000.0);
    assert(ewma(1000.0, 2000.0) == 1300.0);
    assert(expired(0, 1000, 100));
    assert(!expired(950, 1000, 100));
    assert(cooldown_ready(1000, 0, 30));
    assert(!cooldown_ready(1000, 990, 30));
    assert(bounded_rows(300, 256) == 256);
    Facts saved = facts;
    saved.safe_connections = 4;
    saved.link_lifetime_ms = 12345;
    saved.successes = 3;
    saved.failures = 1;
    saved.updated_ms = 777;
    Facts loaded;
    assert(parse(serialize(saved), loaded));
    assert(loaded.needs_referer == Tri::yes && loaded.safe_connections == 4);
    assert(loaded.link_lifetime_ms == 12345 && loaded.updated_ms == 777);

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
        # Group commit snapshots every slot's committed cursor, flushes once,
        # then persists all of them in one transaction.
        self.assertIn("download_tuning::group_commit_due(", checkpoint)
        self.assertIn("db.checkpoint_many(row.id, snapshot)", checkpoint)
        self.assertIn("download_tuning::snapshot_still_current(", checkpoint)
        self.assertIn("state.committed", transfer)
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

    def test_progress_window_has_its_own_taskbar_progress(self):
        dialogs2 = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8")
        self.assertIn("WS_EX_APPWINDOW", dialogs2)
        self.assertIn("ITaskbarList3", MAIN)
        self.assertIn("SetProgressValue(", MAIN)
        self.assertIn("TBPF_PAUSED", MAIN)  # yellow while paused
        self.assertIn("TBPF_NOPROGRESS", MAIN)
        # Peer window: no owner, and losing activation drops it behind.
        self.assertIn("WM_ACTIVATE", dialogs2)
        self.assertIn("HWND_BOTTOM", dialogs2)
        self.assertIn("HWND_NOTOPMOST", dialogs2)

    def test_ui_updates_are_coalesced(self):
        app = MAIN[MAIN.index("struct App {"):]
        post = app[app.index("void post_updated("):]
        post = post[:post.index("std::vector<Store::QueueInfo> queues;")]
        self.assertIn("download_tuning::kUiUpdateCoalesceMs", post)
        self.assertIn("PostMessageW(window, WM_UPDATED", post)


if __name__ == "__main__":
    unittest.main()
