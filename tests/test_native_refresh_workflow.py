"""S4: interactive Refresh Address replaces the silent HTML refresh scan.

The matching rules live in ``native/refresh_wait.h`` and are compiled and
executed here with Zig (pure header, no Windows dependency).  The workflow
itself is UI driven, so ``native/main.cpp`` is pinned with source invariants:
the wait is UI-only/in-memory, the host inserts captures normally, matching
new rows are claimed into the EXISTING job, reservation is released, a failed
accept never discards the capture, and stopping reports honestly.

An optional native executable can be supplied for the normal self-test:

    set MYDM_NATIVE_TEST_EXE=D:\\mydm-s4-refresh-<GUID>\\MyDMNative.exe
    python -m unittest tests.test_native_refresh_workflow -v
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native"
MAIN = NATIVE / "main.cpp"
HEADER = NATIVE / "refresh_wait.h"
ZIG = shutil.which("zig") or os.environ.get("ZIG")
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))

HARNESS = r"""
#include "refresh_wait.h"
#include "http_parity.h"

#include <cstdio>
#include <string>
#include <string_view>

static int failures = 0;
static void check(bool ok, const char* name) {
    if (!ok) { std::printf("FAIL %s\n", name); ++failures; }
}

int main() {
    using namespace refresh_wait;

    // Page-key normalization (Python refresh_wait._page_key).
    check(page_key("HTTPS://Example.COM/Path/?q=1#frag") ==
              "https://example.com/Path?q=1", "page_key normalize");
    check(page_key("http://example.com") == "http://example.com",
          "page_key bare host");
    check(page_key("http://example.com///") == "http://example.com",
          "page_key trailing slashes");
    check(page_key("https://example.com/a?b=1") ==
              "https://example.com/a?b=1", "page_key keeps query");
    check(page_key("https://example.com/a#frag?not-query") ==
              "https://example.com/a", "page_key drops fragment");
    check(page_key("ftp://example.com/x").empty(), "page_key rejects ftp");
    check(page_key("not a url").empty(), "page_key rejects text");
    check(page_key("http:///no-host").empty(), "page_key rejects no host");
    check(page_key("").empty(), "page_key rejects empty");
    // Path case is significant; scheme/host are not.
    check(page_key("https://Example.com/Case") == "https://example.com/Case",
          "page_key keeps path case");

    Wait wait;
    wait.active = true;
    wait.task_id = 7;
    wait.page_key = page_key("https://site.example/download/");
    wait.expected_filename = "movie.mkv";
    wait.expected_size = 1000;
    wait.max_id = 10;

    Offer offer;
    offer.filename = "movie.mkv";
    offer.file_size = 1000;
    offer.source_url = "https://SITE.example/download";

    check(match(wait, offer) == Match::exact, "exact source page");
    Offer tab = offer;
    tab.source_url.clear();
    tab.tab_url = "https://site.example/download/";
    check(match(wait, tab) == Match::exact, "tab page matches");
    Offer referer = offer;
    referer.source_url.clear();
    referer.referer = "https://SITE.example/download/";
    check(match(wait, referer) == Match::exact, "referer page matches");
    Offer wrong = offer;
    wrong.source_url = "https://other.example/download";
    wrong.tab_url = "https://other.example/";
    wrong.referer = "https://other.example/";
    check(match(wait, wrong) == Match::different_page,
          "different page with same details asks");
    Offer unrelated = wrong;
    unrelated.filename = "other.mkv";
    unrelated.file_size = 42;
    check(match(wait, unrelated) == Match::reject,
          "unrelated capture rejected");
    Offer manual = offer;
    manual.source_url.clear();
    manual.tab_url.clear();
    manual.referer.clear();
    manual.manual = true;
    check(match(wait, manual) == Match::uncertain,
          "manual Add URL with same details asks");

    Offer old = offer;
    old.row_id = 5;
    check(match(wait, old) == Match::reject, "pre-existing row rejected");
    Offer old_boundary = offer;
    old_boundary.row_id = 10;
    check(match(wait, old_boundary) == Match::reject,
          "max id row rejected");
    Offer fresh = offer;
    fresh.row_id = 11;
    check(match(wait, fresh) == Match::exact, "new row is a candidate");

    Offer folded = offer;
    folded.filename = "MOVIE.MKV";
    check(match(wait, folded) == Match::exact, "casefolded filename");

    // Auto-numbered duplicate names are the same file family.
    check(strip_numbered_suffix("movie (1).mp4") == "movie.mp4",
          "strip numbered suffix");
    check(strip_numbered_suffix("movie (12).mkv") == "movie.mkv",
          "strip multi-digit suffix");
    check(strip_numbered_suffix("movie.mp4") == "movie.mp4",
          "plain name unchanged");
    check(strip_numbered_suffix("movie (1)") == "movie (1)",
          "no extension unchanged");
    check(strip_numbered_suffix("(1).mp4") == "(1).mp4",
          "empty stem unchanged");
    Offer numbered = offer;
    numbered.filename = "movie (1).mkv";
    check(match(wait, numbered) == Match::exact, "numbered exact");
    Offer numbered_unknown = numbered;
    numbered_unknown.file_size = -1;
    check(match(wait, numbered_unknown) == Match::uncertain,
          "numbered unknown size asks");
    Offer numbered_page = numbered;
    numbered_page.source_url = "https://other.example/download";
    numbered_page.tab_url.clear();
    numbered_page.referer.clear();
    check(match(wait, numbered_page) == Match::different_page,
          "numbered different page asks");
    check(reserve_from_auto_start(wait, 11, "https://other.example/", "",
                                  "", "movie (12).mkv", -1),
          "numbered capture reserved");
    Offer numbered_unrelated = numbered_page;
    numbered_unrelated.filename = "other (1).mkv";
    numbered_unrelated.file_size = 42;
    check(match(wait, numbered_unrelated) == Match::reject,
          "numbered unrelated still rejected");
    Offer unknown = offer;
    unknown.file_size = -1;
    check(match(wait, unknown) == Match::uncertain, "unknown size");
    Offer mismatch = offer;
    mismatch.file_size = 999;
    check(match(wait, mismatch) == Match::uncertain, "size mismatch");
    Offer renamed = offer;
    renamed.filename = "movie.part";
    check(match(wait, renamed) == Match::uncertain, "name mismatch");
    Wait no_size = wait;
    no_size.expected_size = 0;
    check(match(no_size, offer) == Match::uncertain,
          "unknown old size is never exact");

    // INTEGER PRIMARY KEY may reuse a deleted maximum id: created_at decides.
    Wait reused = wait;
    reused.max_created_at = 100;
    Offer same_id = offer;
    same_id.row_id = 10;
    same_id.created_at = 101;
    check(match(reused, same_id) == Match::exact,
          "reused id with newer timestamp");
    same_id.created_at = 99;
    check(match(reused, same_id) == Match::reject,
          "old row timestamp rejected");
    Offer higher_id = offer;
    higher_id.row_id = 11;
    higher_id.created_at = 0;
    check(match(reused, higher_id) == Match::exact,
          "id above watermark accepted");

    // A rejected offer must not end the wait: the next matching one claims.
    int claimed = 0;
    for (const Offer& candidate : {unrelated, offer}) {
        if (match(wait, candidate) == Match::reject) continue;
        if (auto_accept(wait, candidate)) ++claimed;
    }
    check(claimed == 1, "reject continues waiting");
    check(wait.active, "wait stays active after rejection");

    // Reservation from auto-start.
    check(reserve_from_auto_start(wait, 11, "https://site.example/download",
                                  ""), "new matching row reserved");
    check(reserve_from_auto_start(wait, 11, "", "",
                                  "https://site.example/download"),
          "tab page reserved");
    check(!reserve_from_auto_start(wait, 10, "https://site.example/download",
                                   ""), "old job not reserved");
    // The job being refreshed itself is always held for the whole wait so a
    // queue start cannot launch it with the old link mid-refresh.
    check(reserve_from_auto_start(wait, 7, "https://other.example/", "",
                                  "", "unrelated.bin", 42),
          "refreshing target job reserved");
    check(!reserve_from_auto_start(wait, 11, "https://other.example/", ""),
          "unrelated row not reserved");
    check(reserve_from_auto_start(wait, 11, "https://other.example/", "",
                                  "", "movie.mkv", 1000),
          "same file details from another page reserved");
    check(!reserve_from_auto_start(wait, 11, "https://other.example/", "",
                                   "", "other.mkv", 42),
          "unrelated details not reserved");
    check(reserve_from_auto_start(wait, 11, "",
                                  "https://site.example/download"),
          "referer reserved");
    Wait inactive = wait;
    inactive.active = false;
    check(!reserve_from_auto_start(inactive, 11,
                                   "https://site.example/download", ""),
          "inactive wait reserves nothing");

    // Timeout reporting.
    check(!timeout_expired(0, 999, 1000), "timeout not reached");
    check(timeout_expired(0, 1000, 1000), "timeout reached");
    check(!timeout_expired(2000, 1000, 1000), "clock going backwards");

    // One interactive wait at a time.
    Wait free_wait;
    check(can_start(free_wait), "no wait active");
    free_wait.active = true;
    check(!can_start(free_wait), "second wait refused");

    // Partial bytes survive only through the validator/length-safe path.
    auto saved = http_parity::saved_validator(std::wstring_view(L"\"etag-1\""));
    auto other = http_parity::saved_validator(std::wstring_view(L"\"etag-2\""));
    auto empty = http_parity::saved_validator(std::wstring_view(L""));
    check(http_parity::may_preserve_partial(100, 100, saved, saved),
          "matching validator preserves");
    check(!http_parity::may_preserve_partial(100, 101, saved, saved),
          "length mismatch discards");
    check(!http_parity::may_preserve_partial(100, 100, saved, other),
          "validator mismatch discards");
    check(!http_parity::may_preserve_partial(100, 100, saved, empty),
          "missing new validator discards");

    std::printf("%d failures\n", failures);
    return failures ? 1 : 0;
}
"""


def slice_between(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


@unittest.skipUnless(ZIG, "Zig is required to execute the pure header")
class RefreshHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-s4-refresh-")
        folder = pathlib.Path(cls.temp.name)
        source = folder / "refresh_harness.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        binary = folder / "refresh_harness.exe"
        env = dict(os.environ)
        env.update(TEMP=cls.temp.name, TMP=cls.temp.name,
                   ZIG_GLOBAL_CACHE_DIR=str(folder / "zig-global"),
                   ZIG_LOCAL_CACHE_DIR=str(folder / "zig-local"))
        proc = subprocess.run(
            [ZIG, "c++", str(source), "-std=c++20", "-I", str(NATIVE),
             "-o", str(binary)],
            capture_output=True, text=True, timeout=300, env=env)
        if proc.returncode != 0:
            raise AssertionError(
                "harness build failed:\n" + proc.stdout + proc.stderr)
        cls.binary = binary

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_matching_rules_execute(self):
        proc = subprocess.run([str(self.binary)], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("0 failures", proc.stdout)


class RefreshWorkflowSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = MAIN.read_text(encoding="utf-8", errors="replace")
        cls.text = text
        cls.request = slice_between(
            text, "void request_refresh_address(",
            "// One-time terminal-error presentation")
        cls.accept = slice_between(
            text, "bool accept_refresh_offer(App* app, const Row& capture) {",
            "// --- Smart refresh offers")
        cls.store_accept = slice_between(
            text, "bool accept_refreshed_capture(",
            "struct QueueInfo {")
        cls.scan = slice_between(
            text, "void scan_refresh_candidates(App* app) {",
            "void stop_refresh_wait(")
        cls.stop = slice_between(
            text, "void stop_refresh_wait(App* app, bool report) {",
            "// --- Remove confirmation")
        cls.advance = slice_between(
            text, "void advance_queue(App* app) {",
            "// Python _start_queue_named")
        cls.enqueue = slice_between(
            text, "std::string enqueue_capture(",
            "std::string native_message(")
        cls.normalize = slice_between(
            text, "std::string normalize_capture(",
            "// Persist one validated capture")
        cls.waiting_proc = slice_between(
            text, "LRESULT CALLBACK refresh_waiting_proc(",
            "void show_refresh_waiting_window")

    def test_header_is_shared_pure_logic(self):
        self.assertIn('#include "refresh_wait.h"', self.text)
        header = HEADER.read_text(encoding="utf-8")
        for forbidden in ("windows.h", "sqlite3", "ShellExecute", "MessageBox"):
            self.assertNotIn(forbidden, header)
        self.assertIn("namespace refresh_wait", header)
        # Only the startup cleanup may mention legacy mailbox keys.
        self.assertEqual(self.text.count("kLegacyOfferKeys"), 1)
        self.assertNotIn('"refresh_offer_', self.text)

    def test_wait_is_in_memory_and_registers_one_wait(self):
        self.assertIn("refresh_wait::page_key(utf8(source))", self.request)
        self.assertIn("MB_OKCANCEL", self.request)
        self.assertIn('native.update(row.id, "paused"', self.request)
        self.assertIn("app->refresh_wait = wait", self.request)
        self.assertIn("wait.max_id = std::max(wait.max_id, other.id)",
                      self.request)
        self.assertIn(
            "wait.max_created_at = std::max(wait.max_created_at, other.created_at)",
            self.request)
        self.assertIn("show_refresh_waiting_window(app, row.filename)",
                      self.request)
        self.assertIn('ShellExecuteW(hwnd, L"open", source.c_str()',
                      self.request)
        self.assertIn("The page could not be opened in your browser",
                      self.request)
        # No persisted mailbox and no silent HTML scanner on this path.
        self.assertNotIn("set_setting", self.request)
        self.assertNotIn("save_refresh_wait_settings", self.request)
        self.assertNotIn("manual_refresh_worker", self.request)
        self.assertNotIn("refresh_expired_link", self.request)

    def test_tab_url_is_used_for_capture_page(self):
        self.assertIn("out.tab_url = wide(captured.tab_url)", self.normalize)
        self.assertIn("!capture.tab_url.empty()", self.enqueue)
        self.assertIn("capture.tab_url", self.enqueue)

    def test_queue_reserves_and_releases_waiting_page_rows(self):
        self.assertIn("refresh_wait_reserves(app, id, row)", self.advance)
        self.assertIn("refresh_wait_reserves(app, id, db.find(id))",
                      self.advance)
        self.assertIn("refresh_wait_reserves(app, id, queued_row)",
                      self.advance)
        # A non-accepted capture is released to the normal flow: the wait
        # keeps running and never matches that same row version again.
        self.assertIn("void reject_refresh_row(App* app, const Row& row)",
                      self.text)
        self.assertIn("app->refresh_rejected[row.id] = refresh_identity(row);",
                      self.text)
        self.assertNotIn('db.update(candidate.id, "paused"', self.scan)
        # Ending the wait for any reason also releases reservations.
        self.assertIn("advance_queue(app);", self.stop)
        self.assertIn("refresh_rejected.clear();", self.stop)
        # A rejection belongs to one row version, not to a reusable id: a
        # capture replaced under the same id is evaluated again.
        self.assertIn("bool refresh_row_rejected(App* app, const Row& row)",
                      self.text)
        self.assertIn("it->second == refresh_identity(row)", self.text)
        self.assertIn("app->refresh_rejected.erase(it);", self.text)

    def test_accept_is_atomic_and_never_loses_the_capture(self):
        self.assertIn(
            "accept_refreshed_capture(task.id, capture.id, capture.url",
            self.accept)
        self.assertIn("MoveFileExW(partial.c_str(), backup.c_str()",
                      self.accept)
        self.assertIn("MoveFileExW(backup.c_str(), partial.c_str()",
                      self.accept)
        self.assertIn("existing download was left unchanged", self.accept)
        self.assertIn("capture was kept as a separate download", self.accept)
        # Old partial is deleted only after the atomic acceptance committed
        # (the earlier DeleteFileW only clears a stale backup).
        self.assertEqual(self.accept.count("DeleteFileW(backup.c_str())"), 2)
        self.assertLess(self.accept.index("accept_refreshed_capture("),
                        self.accept.rindex("DeleteFileW(backup.c_str())"))
        # No network probe on the UI thread and no non-atomic row surgery.
        self.assertNotIn("probe_segment_source", self.accept)
        self.assertNotIn("may_preserve_partial", self.accept)
        self.assertNotIn("request_start(", self.accept)
        self.assertNotIn("db.remove(", self.accept)
        self.assertIn("advance_queue(app)", self.accept)

    def test_store_acceptance_transaction_rolls_back_together(self):
        for expected in (
                "BEGIN IMMEDIATE", "ROLLBACK", "COMMIT",
                "done=0,size=0,validator=''", "resume_override=1",
                "error_message='',error_code=''",
                "DELETE FROM native_jobs WHERE id=?",
                "sqlite3_changes(db) == 1"):
            self.assertIn(expected, self.store_accept)

    def test_scan_claims_new_rows_and_reject_continues(self):
        self.assertNotIn("row.id <= wait.max_id", self.scan)
        self.assertIn("refresh_row_rejected(app, row)", self.scan)
        self.assertIn('row.status != L"queued"', self.scan)
        self.assertIn("app->prompting_ids.count(row.id)", self.scan)
        self.assertIn("app->prompt_queue.contains(row.id)", self.scan)
        self.assertIn("offer.created_at = row.created_at;", self.scan)
        # One bounded probe per capture, then classification.  Probe bookkeeping
        # is tied to the row version so a replaced capture is probed again.
        self.assertIn("start_refresh_probe(app, candidate)", self.scan)
        self.assertIn("handle_refresh_probe_result(app, probe)", self.scan)
        self.assertIn("app->refresh_probe_results.find(candidate.id)",
                      self.scan)
        self.assertIn("ready = probe.identity == identity;", self.scan)
        self.assertNotIn("refresh_wait::auto_accept(wait, offer)", self.scan)

    def test_timer_scans_before_prompting(self):
        # The capture host is a separate process and cannot post WM_UPDATED,
        # so the main timer must scan before the File Info prompt opens.
        timer = slice_between(self.text, "case WM_TIMER:",
                              "case WM_UPDATE_OFFER:")
        self.assertIn("scan_refresh_candidates(app);", timer)
        self.assertLess(timer.index("scan_refresh_candidates(app);"),
                        timer.index("prompt_for_awaiting_rows(app);"))

    def test_stop_reports_no_replacement_without_discarding_rows(self):
        self.assertIn("No replacement address was found", self.stop)
        self.assertIn("refresh_wait = refresh_wait::Wait{}", self.stop)
        self.assertNotIn("remove(", self.stop)

    def test_timeout_path_is_wired_into_the_waiting_timer(self):
        self.assertIn("SetTimer(hwnd, 1", self.waiting_proc)
        self.assertIn(
            "timeout_expired(state->started, GetTickCount64())",
            self.waiting_proc)
        self.assertIn("stop_refresh_wait(state->app, true)",
                      self.waiting_proc)
        self.assertNotIn("manual_refresh_stop", self.waiting_proc)

    def test_startup_clears_legacy_wait_state(self):
        self.assertIn("clear_refresh_wait_settings(store);", self.text)
        self.assertIn("finish_refresh_swap(&app, store, true);", self.text)

    def test_wait_claims_before_the_file_info_prompt(self):
        updated = slice_between(self.text, "case WM_UPDATED:",
                                "case WM_COMMAND:")
        self.assertLess(updated.index("scan_refresh_candidates(app);"),
                        updated.index("prompt_for_awaiting_rows(app);"))
        prompt = slice_between(self.text, "void prompt_for_awaiting_rows(App* app) {",
                               "LRESULT CALLBACK")
        self.assertIn("refresh_wait_reserves(app, row.id, row)", prompt)

    def test_progress_window_survives_the_initial_refresh_attempt(self):
        progress = slice_between(
            self.text, "void refresh_progress(Store& native",
            "bool start(long long id, const std::wstring& origin = L\"queue\");")
        self.assertIn(
            "existing != progress_windows.end() && !is_running(row.id)",
            progress)
        self.assertIn("deferred_progress.count(row.id)", progress)

    def test_matching_capture_uses_receipt_and_file_info_overlay(self):
        self.assertIn("MyDMNativeRefreshReceived", self.text)
        self.assertIn("show_refresh_received_window", self.text)
        self.assertIn("WM_REFRESH_RECEIPT_DONE", self.text)
        self.assertIn("present_progress_window", self.text)
        dialogs = (NATIVE / "ui_dialogs.h").read_text(encoding="utf-8")
        self.assertIn("prompt_over_self", dialogs)
        overlay = slice_between(dialogs, "if (msg == kInfoOverlayMessage",
                                "if (msg == WM_TIMER")
        self.assertLess(overlay.index("EnableWindow(hwnd, FALSE)"),
                        overlay.index("state->input.prompt_over_self(hwnd)"))
        self.assertIn("overlay_handled = true", overlay)
        self.assertIn("EnableWindow(hwnd, TRUE)", overlay)

    def test_one_wait_token_and_topmost_window(self):
        self.assertIn("refresh_wait_busy(app, hwnd)", self.request)
        self.assertNotIn("close any previous wait silently", self.request)
        self.assertIn("refresh_wait::can_start(app->refresh_wait)",
                      self.text)
        show = slice_between(
            self.text, "void show_download_error(App* app, const Row& row) {",
            "// S10b: drag-out")
        self.assertIn("refresh_wait_busy(app, app->window)", show)
        self.assertIn("app->is_running(row.id)", show)
        self.assertIn("app->error_shown", show)
        self.assertIn("app->resumed_for_error.erase(row.id)", show)
        self.assertNotIn("MB_YESNO", show)
        self.assertIn("request_refresh_address(app, app->window, row, true)",
                      show)
        waiting = slice_between(
            self.text, "void show_refresh_waiting_window(",
            "// --- Interactive Refresh Address")
        self.assertIn("WS_EX_TOPMOST", waiting)
        self.assertIn("WS_EX_APPWINDOW", waiting)
        self.assertIn("nullptr, nullptr, GetModuleHandleW", waiting)
        # Released when the job is deleted elsewhere or finishes.
        self.assertIn("if (refresh_wait_owns_task(app, id))", self.text)
        self.assertIn(
            'target.id != wait.task_id || target.status == L"completed"',
            self.text)
        self.assertIn("stop_refresh_wait(app, false);", self.text)


@unittest.skipUnless(EXE.is_file(), "MYDM_NATIVE_TEST_EXE is not built")
class RefreshNativeSelfTest(unittest.TestCase):
    def test_normal_self_test(self):
        with tempfile.TemporaryDirectory(prefix="mydm-s4-selftest-") as temp:
            env = dict(os.environ)
            env.update(LOCALAPPDATA=temp, APPDATA=temp, USERPROFILE=temp,
                       TEMP=temp, TMP=temp)
            proc = subprocess.run(
                [str(EXE), "--self-test",
                 str(pathlib.Path(temp) / "self.sqlite3")],
                env=env, capture_output=True, text=True, timeout=300)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
