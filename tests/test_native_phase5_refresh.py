"""Phase 5 source checks: refreshed jobs stay parked during a wait, comparison
diagnostics carry both sides without URLs, and accepted fresh links are shown
in Address fields while the durable original URL is kept for minting."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8", errors="replace")
WAIT_H = (ROOT / "native" / "refresh_wait.h").read_text(
    encoding="utf-8", errors="replace")


def slice_between(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def slice_from(text, start, length):
    begin = text.index(start)
    return text[begin:begin + length]


class Phase5RefreshSourceTests(unittest.TestCase):
    def test_refresh_target_is_reserved_from_queue_and_schedule_start(self):
        reserve = slice_between(
            MAIN, "bool refresh_wait_reserves(App* app", "bool confirm_refresh_capture(")
        self.assertIn("if (id == app->refresh_wait.task_id) return true;", reserve)
        # The header decision must also protect the target row itself.
        header = slice_between(
            WAIT_H, "inline bool reserve_from_auto_start(",
            "inline bool timeout_expired(")
        self.assertIn("if (row_id == wait.task_id) return true;", header)
        manual = slice_between(
            MAIN, "bool start_queue_named(App* app", "bool stop_queue_named(")
        self.assertIn("hold_id = app->refresh_wait.task_id", manual)
        self.assertIn("apply_manual_queue_state(name, true, ignored, hold_id)",
                      manual)
        store_manual = slice_between(
            MAIN, "bool apply_manual_queue_state(", "bool record_retry(")
        self.assertIn("AND id!=?2", store_manual)
        self.assertIn("if (running) sql.sqlite3_bind_int64(st, 2, hold_id);",
                      store_manual)
        advance = slice_from(MAIN, "void advance_queue(App* app)", 12000)
        self.assertIn("refresh_hold_id = app->refresh_wait.task_id", advance)
        self.assertIn("apply_schedule_start(info.name, plan.fire_key,", advance)
        self.assertIn("refresh_hold_id))", advance)
        store_schedule = slice_between(
            MAIN, "bool apply_schedule_start(", "bool apply_schedule_stop(")
        self.assertIn("AND status='paused' AND id!=?2", store_schedule)

    def test_refresh_compare_trace_logs_both_sides_without_urls(self):
        start = slice_between(MAIN, "void start_refresh_probe(App* app",
                              "bool handle_refresh_probe_result(")
        trace = slice_between(start, "const auto safe = [](const std::string& value)",
                              "trace_io::append(line);")
        for field in ("job_name=", "job_size=", "job_type=", "job_status=",
                      "job_queue=", "capture_name=", "capture_size=",
                      "capture_type=", "capture_extension=",
                      "capture_status=", "capture_queue="):
            self.assertIn(field, trace)
        # Neither side's URL (or any header/cookie) is written to the trace.
        self.assertNotIn("task.url", trace)
        self.assertNotIn("capture.url", trace)
        self.assertNotIn("headers", trace.lower())
        self.assertNotIn("cookie", trace.lower())
        self.assertIn("sanitize_error_text", trace)

    def test_display_url_is_persisted_separately_from_durable_url(self):
        self.assertIn(
            "ALTER TABLE native_jobs ADD COLUMN display_url TEXT NOT NULL "
            "DEFAULT ''", MAIN)
        self.assertIn("static std::wstring shown_url(const Row& row)", MAIN)
        self.assertIn("return !row.display_url.empty() ? row.display_url : row.url;",
                      MAIN)
        # Migration and reads/writes include the new column.
        self.assertIn("run_origin,direct,display_url ", MAIN)
        self.assertIn("r.display_url = wide(text(st, 37));", MAIN)
        self.assertIn("row.display_url = wide(text(st, 37));", MAIN)
        self.assertIn("bind_text_value(st, 16, utf8(row.display_url));", MAIN)

    def test_address_fields_show_accepted_link_but_store_keeps_original(self):
        properties = slice_from(MAIN, "void open_properties_dialog(App* app", 6000)
        self.assertIn("input.url = utf8(Store::shown_url(row));", properties)
        snapshot = slice_between(MAIN,
            "ui_dialogs2::ProgressSnapshot progress_snapshot_for_row(",
            "bool open_progress_window_for_job(")
        self.assertIn("snap.url = utf8(Store::shown_url(row));", snapshot)
        progress = slice_between(MAIN, "void refresh_progress(Store& native",
            "bool start(long long id, const std::wstring& origin = L\"queue\");")
        self.assertIn("snap.url = utf8(Store::shown_url(row));", progress)
        completion = slice_from(MAIN, "bool show_completion_window(App* app", 4000)
        self.assertIn("state->url = Store::shown_url(row);", completion)
        # The row details panel uses the same display address.
        detail = slice_from(MAIN, 'L"Select a download to see its details.', 500)
        self.assertNotIn("Store::shown_url", detail)
        self.assertIn('L"\\r\\n" + Store::shown_url(*row)', MAIN)

    def test_capture_adoption_updates_display_url_not_durable_url(self):
        accept = slice_between(MAIN, "bool accept_refreshed_capture(",
                               "bool adopt_refreshed_capture(")
        self.assertIn("UPDATE native_jobs SET display_url=?1,headers=?2,", accept)
        self.assertNotIn("SET url=?1", accept)
        adopt = slice_between(MAIN, "bool adopt_refreshed_capture(",
                              "bool restart_refresh_capture(")
        self.assertIn("UPDATE native_jobs SET display_url=?1,headers=?2,", adopt)
        self.assertNotIn("SET url=?1", adopt)
        restart = slice_between(MAIN, "bool restart_refresh_capture(",
                                "void start_refresh_probe(")
        self.assertIn("replacement.url = old.url;", restart)
        self.assertIn("replacement.display_url = capture.url;", restart)
        attempt = slice_between(MAIN, "void run_download_once(App* app",
                                "void run_download(App* app")
        self.assertIn("else if (!row.display_url.empty()) row.url = row.display_url;",
                      attempt)
        # Reload after the segmented attempt keeps the accepted/hint URL.
        after_segmented = attempt[attempt.index("try_segmented(app, row, db, stop)"):]
        self.assertIn("else if (!row.display_url.empty()) row.url = row.display_url;",
                      after_segmented)
        # The signed final-URL hint stays in native_settings; it never becomes
        # the persisted display/durable URL.
        evidence = slice_between(MAIN, "bool move_capture_evidence(",
                                 "long long swap_in_replacement(")
        self.assertIn("capture_parity::signed_hint_key(task_id)", evidence)
        self.assertIn("capture_parity::signed_hint_time_key(task_id)", evidence)
        self.assertNotIn("display_url", evidence)

    def test_receipt_keeps_progress_deferred_until_dismissed(self):
        present = slice_between(MAIN, "void present_progress_window(",
                                "bool schedule_active(")
        self.assertIn("if (!force && app->deferred_progress.count(task_id)) return;",
                      present)
        receipts = slice_between(MAIN, "case WM_REFRESH_RECEIPT_DONE:",
                                 "case WM_UPDATED:")
        self.assertIn("deferred_progress.erase", receipts)
        self.assertIn("present_progress_window", receipts)
        fallback = slice_between(MAIN, "if (!show_refresh_received_window(",
                                 "} else {")
        self.assertIn("deferred_progress.erase(result.wait_task);", fallback)


if __name__ == "__main__":
    unittest.main()
