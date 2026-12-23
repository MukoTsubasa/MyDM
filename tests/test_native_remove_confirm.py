"""Source-level assertions for the remove-confirmation and completion popups.

The remove dialog runs a modal Win32 message loop (show_remove_confirm), so
there is no runtime seam a Python test can drive; like the compile-only style
of tests/test_native_ui_dialogs.py these checks assert the exact user-facing
literals and the persisted-setting wiring in native/main.cpp.
"""

import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8",
                                                 errors="replace")


class RemoveConfirmDialogTest(unittest.TestCase):
    def setUp(self):
        start = SOURCE.index("struct RemoveConfirmState")
        end = SOURCE.index("bool show_remove_confirm", start)
        self.region = SOURCE[start:end]

    def test_idm_reference_literals(self):
        self.assertEqual(SOURCE.count("Confirm deletion of downloads"), 1)
        self.assertEqual(SOURCE.count(
            "Delete completely downloaded files from your hard disk as well."
            " Be careful !"), 1)
        # The completion popup already owns this literal; the remove dialog
        # must have its own copy.
        self.assertEqual(self.region.count("Don't show this dialog again"), 1)

    def test_no_is_the_safe_default_button(self):
        self.assertEqual(self.region.count("BS_DEFPUSHBUTTON"), 1)
        self.assertGreater(self.region.index("BS_DEFPUSHBUTTON"),
                           self.region.index('L"No"'))
        self.assertLess(self.region.index('L"Yes"'),
                        self.region.index('L"No"'))

    def test_disk_delete_checkbox_is_conditional(self):
        self.assertIn("EnableWindow(state->files_check, "
                      "state->can_delete_files)", self.region)

    def test_confirm_gate_skips_purely_incomplete_native_selection(self):
        start = SOURCE.index('if (LOWORD(wparam) == ID_REMOVE) {')
        end = SOURCE.index('if (LOWORD(wparam) == ID_CLEAR_HOST_PROFILES)',
                           start)
        remove = SOURCE[start:end]
        # A selection with only incomplete native rows (no legacy history)
        # must remove without confirmation and never delete files on disk.
        self.assertIn("bool recycle = false;", remove)
        self.assertIn("bool proceed = true;", remove)
        self.assertIn("if (can_delete_files || !history.empty())", remove)
        self.assertEqual(remove.count("show_remove_confirm("), 1)
        gate = remove.index("if (can_delete_files || !history.empty())")
        self.assertLess(remove.index("bool proceed = true;"), gate)
        self.assertLess(gate, remove.index("show_remove_confirm("))
        self.assertLess(remove.index("show_remove_confirm("),
                        remove.index("if (proceed && !app->shutdown)"))
        self.assertIn("app->pending_removals.emplace(id, recycle);", remove)
        self.assertIn("for (const auto& key : history)", remove)

    def test_remembered_choice_settings(self):
        self.assertIn('"remove_confirm_dont_show"', SOURCE)
        self.assertIn('"remove_confirm_last_delete_files"', SOURCE)
        self.assertIn('setting("remove_confirm_dont_show") == L"1"', SOURCE)
        self.assertIn('setting("remove_confirm_last_delete_files") == L"1"',
                      SOURCE)

    def test_completion_popup_label(self):
        self.assertEqual(SOURCE.count("The file saved as"), 1)
        self.assertNotIn("Saved as:", SOURCE)


if __name__ == "__main__":
    unittest.main()
