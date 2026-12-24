"""Source invariants for the origin-evidence storage/replay and the
Connecting -> Send GET loop. The loop itself is Windows/EXE-only."""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
PARITY = (ROOT / "native" / "capture_parity.h").read_text(encoding="utf-8")
HTTP = (ROOT / "native" / "http_parity.h").read_text(encoding="utf-8")


class OriginEvidenceTests(unittest.TestCase):
    def test_keys_exist(self):
        for key in ("capture_origin_headers_", "capture_origin_cookies_"):
            self.assertIn(key, PARITY)
        self.assertIn("origin_headers_key", PARITY)
        self.assertIn("origin_cookies_key", PARITY)

    def test_stored_at_capture_enqueue(self):
        begin = MAIN.index("std::string enqueue_capture(")
        enqueue = MAIN[begin:MAIN.index("std::string native_message(", begin)]
        self.assertIn("capture_parity::origin_headers_key(id)", enqueue)
        self.assertIn("capture_parity::origin_cookies_key(id)", enqueue)

    def test_cleared_on_delete(self):
        begin = MAIN.index("bool remove(long long id, bool hide_python_history")
        remove = MAIN[begin:MAIN.index("std::vector<long long> queued_ids", begin)]
        for key in ("signed_hint_key(id)", "signed_hint_time_key(id)",
                    "origin_headers_key(id)", "origin_cookies_key(id)"):
            self.assertIn(key, remove)

    def test_replayed_only_on_the_durable_attempt(self):
        begin = MAIN.index("void run_download_once(App* app")
        once = MAIN[begin:MAIN.index("void prepare_transfer_metadata(", begin)]
        self.assertIn("if (url_override.empty()) {", once)
        self.assertIn("capture_parity::origin_headers_key(id)", once)
        # The hint attempt keeps the final-leg headers (no origin override).
        self.assertIn("if (!url_override.empty()) row.url = url_override;", once)


class ConnectLoopTests(unittest.TestCase):
    def run_download(self):
        begin = MAIN.index("void run_download(App* app")
        return MAIN[begin:MAIN.index("void download(App* app", begin)]

    def test_bounded_loop_and_phases(self):
        run = self.run_download()
        self.assertIn("http_parity::kConnectAttempts", run)
        self.assertIn("connect_backoff_ms(", run)
        self.assertIn("set_connect_phase(id, 0)", run)
        self.assertIn("wait_interruptible", run)
        # Stop is checked every <=50 ms during a backoff wait.
        self.assertIn("waited += 50", run)
        self.assertIn("Sleep(std::min(50", run)

    def test_one_refresh_per_attempt(self):
        run = self.run_download()
        self.assertEqual(run.count("refresh_expired_link("), 1)
        self.assertEqual(run.count("run_download_once("), 3)  # hint, loop, refresh

    def test_loop_skips_fatal_and_paused(self):
        run = self.run_download()
        self.assertIn("if (!expiry && !transient) break;", run)
        self.assertIn('row.status != L"error"', run)

    def test_phase_overlay_in_status_column(self):
        self.assertIn("connect_phase(row.id)", MAIN)
        self.assertIn("connect_phase_text(phase)", MAIN)
        self.assertIn("Connecting\\u2026", MAIN)
        self.assertIn('L"Send GET"', MAIN)
        # Never persisted: only the in-memory map is written.
        self.assertIn("connect_phases[id] = next;", MAIN)
        self.assertNotIn('set_setting("connect_phase', MAIN)

    def test_refresh_activity_stages_show_with_saved_bytes_in_list_and_progress(self):
        for label in ("Connecting\\u2026", "Reading web page\\u2026",
                      "Testing link ", "Requesting address again\\u2026"):
            self.assertIn(label, MAIN)
        refresh = MAIN[MAIN.index("bool refresh_expired_link("):
                       MAIN.index("// Signed-link hint accessors")]
        self.assertIn("set_connect_phase(row.id, 5)", refresh)
        self.assertIn("set_connect_phase(refresh_id, 6)", refresh)
        self.assertIn("set_connect_phase(row.id, 7, tried)", refresh)
        self.assertIn("set_connect_phase(row.id, 8)", refresh)
        # Refresh stages stay visible even with saved bytes and keep the
        # progress window open instead of reporting the transient error.
        overlay = MAIN[MAIN.index("ConnectPhase phase = connect_phase(row.id);"):
                       MAIN.index("ConnectPhase phase = connect_phase(row.id);") + 300]
        self.assertIn("refresh_phase_kind(phase.kind)", overlay)
        self.assertIn("refresh_phase_active(row.id)", MAIN)
        self.assertIn('refresh_phase_kind(connect_phase(id).kind)', MAIN)
        ui = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8")
        self.assertIn("std::string phase_text;", ui)
        self.assertIn('if (!data.phase_text.empty()) v.status_text = data.phase_text;', ui)

    def test_constants(self):
        self.assertIn("kConnectAttempts = 4", HTTP)
        self.assertIn("kConnectRetryAfterCapSeconds = 30", HTTP)


if __name__ == "__main__":
    unittest.main()
