"""Source invariants for the completion popup, the source-page link and the
durable-URL refresh fallback. The UI click itself cannot be automated here."""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
DIALOGS = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8")


class CompletionPopupTests(unittest.TestCase):
    def test_completion_popup_does_not_auto_close(self):
        proc = MAIN[MAIN.index("LRESULT CALLBACK done_proc("):
                    MAIN.index("bool show_completion_window(")]
        self.assertNotIn("SetTimer(hwnd, 1, 8000", proc)
        self.assertNotIn("case WM_TIMER:", proc)
        # It still closes on user action.
        self.assertIn("DestroyWindow(hwnd);", proc)

    def test_completion_setting_still_controls_notifications(self):
        self.assertIn("show_completion_notifications", MAIN)
        self.assertIn("completion_notifications", MAIN)


class SourcePageLinkTests(unittest.TestCase):
    def test_source_link_is_clickable_for_every_row(self):
        begin = MAIN.index("void open_properties_dialog(")
        dialog = MAIN[begin:MAIN.index("void ", MAIN.index("show_file_properties_dialog", begin))]
        # The callback is set unconditionally, not inside a legacy-only branch.
        self.assertIn("input.open_url_callback = &properties_open_link;", dialog)
        self.assertNotIn("if (!row.legacy) {\n        input.callback_context", dialog)

    def test_source_link_is_blue(self):
        self.assertIn("WM_CTLCOLORSTATIC", DIALOGS)
        self.assertIn("RGB(0, 102, 204)", DIALOGS)
        self.assertIn("SetTextColor", DIALOGS)

    def test_stop_button_is_blue_while_selected_is_active(self):
        begin = MAIN.index("bool draw_toolbar_button(")
        draw = MAIN[begin:MAIN.index("LRESULT CALLBACK toolbar_button_proc(", begin)]
        self.assertIn("stop_accent", draw)
        self.assertIn("item->CtlID == ID_PAUSE", draw)
        self.assertIn('row->status == L"downloading"', draw)
        self.assertIn("colors.blue", draw)
        self.assertIn("InvalidateRect(app->pause", MAIN)

    def test_source_prefers_captured_page(self):
        begin = MAIN.index("void open_properties_dialog(")
        dialog = MAIN[begin:MAIN.index("void ", MAIN.index("show_file_properties_dialog", begin))]
        self.assertIn("!row.source_url.empty()", dialog)
        self.assertIn("referer_from_headers(row.headers)", dialog)

    def test_hand_cursor_over_the_link(self):
        self.assertIn("WM_SETCURSOR", DIALOGS)
        self.assertIn("IDC_HAND", DIALOGS)
        self.assertIn("SS_NOTIFY", DIALOGS)
        self.assertIn("STN_CLICKED", DIALOGS)


class DurableRefreshFallbackTests(unittest.TestCase):
    def test_refresh_re_resolves_the_durable_url_once(self):
        begin = MAIN.index("bool refresh_expired_link(")
        refresh = MAIN[begin:MAIN.index("\n}\n", begin)]
        self.assertIn("if (!have_best)", refresh)
        fallback = refresh[refresh.index("if (!have_best)"):]
        # Bounded: one probe, no loop around the fallback.
        self.assertEqual(fallback.count("probe_segment_source("), 1)
        self.assertIn("total == row.size", fallback)
        self.assertIn("return true", fallback)


if __name__ == "__main__":
    unittest.main()
