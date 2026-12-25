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

    def test_incomplete_and_mixed_selection_confirm_permanent_deletion(self):
        start = SOURCE.index('if (LOWORD(wparam) == ID_REMOVE) {')
        end = SOURCE.index('if (LOWORD(wparam) == ID_CLEAR_HOST_PROFILES)',
                           start)
        remove = SOURCE[start:end]
        # Incomplete rows now always go through a confirmation that says
        # partial data is permanently deleted; mixed selections add the
        # explicit opt-in checkbox (default unticked).
        self.assertIn("RemoveDecision decision;", remove)
        self.assertEqual(remove.count("show_remove_confirm("), 1)
        self.assertLess(remove.index("show_remove_confirm("),
                        remove.index("if (proceed && !app->shutdown)"))
        self.assertIn("app->pending_removals.emplace(id, decision.recycle);",
                      remove)
        self.assertIn("if (!decision.delete_incomplete)", remove)
        self.assertIn("for (const auto& key : history)", remove)
        self.assertIn("Also delete incomplete downloads", self.region)
        self.assertIn("Partial data is permanently deleted", self.region)
        self.assertIn("Partial data of incomplete downloads is permanently deleted",
                      self.region)
        # "Also delete incomplete downloads" starts unticked.
        self.assertNotIn("BST_CHECKED", self.region.split(
            "Also delete incomplete downloads", 1)[0][-200:])

    def test_mixed_prompt_has_its_own_remembered_settings(self):
        self.assertIn('"remove_confirm_mixed_dont_show"', SOURCE)
        self.assertIn('"remove_confirm_mixed_delete_files"', SOURCE)
        self.assertIn('"remove_confirm_mixed_delete_incomplete"', SOURCE)
        self.assertIn('setting("remove_confirm_mixed_dont_show") == L"1"',
                      SOURCE)
        self.assertIn('setting("remove_confirm_mixed_delete_incomplete") == L"1"',
                      SOURCE)
        # Options reset clears both the completed-only and mixed choices.
        self.assertIn('"Show remove-confirmation prompts again (reset hidden prompts)"',
                      (ROOT / "native" / "ui_windows.h").read_text(encoding="utf-8"))
        self.assertIn('"remove_confirm_mixed_dont_show"', SOURCE)

    def test_incomplete_removal_deletes_owned_data_permanently(self):
        body = SOURCE[SOURCE.index("bool delete_incomplete_job_data"):]
        body = body[:body.index("void finish_download_removals")]
        for needle in ('row.partial_path', '.media', '.refresh-',
                       'delete_tree_permanently', 'delete_file_permanently'):
            self.assertIn(needle, body)
        finish = SOURCE[SOURCE.index("void finish_download_removals"):]
        finish = finish[:finish.index("// Real exit path shared")]
        self.assertIn("row.status != L\"completed\"", finish)
        self.assertIn("delete_incomplete_job_data(app, native, row)", finish)
        self.assertIn("recycle_file_to_bin(app->window, row.path)", finish)
        self.assertNotIn("recycle_file_to_bin(app->window, recyclable)",
                         finish)
        self.assertIn("app->pause_job(id);", finish)

    def test_remembered_choice_settings(self):
        self.assertIn('"remove_confirm_dont_show"', SOURCE)
        self.assertIn('"remove_confirm_last_delete_files"', SOURCE)
        self.assertIn('setting("remove_confirm_dont_show") == L"1"', SOURCE)
        self.assertIn('setting("remove_confirm_last_delete_files") == L"1"',
                      SOURCE)

    def test_completion_popup_label(self):
        self.assertEqual(SOURCE.count("The file saved as"), 1)
        self.assertNotIn("Saved as:", SOURCE)

    def test_completion_popup_is_titled_and_gets_a_taskbar_button(self):
        body = SOURCE[SOURCE.index("bool show_completion_window("):]
        body = body[:body.index("void show_completion(App* app", 0)]
        self.assertIn("WS_CAPTION", body)
        self.assertIn("WS_MINIMIZEBOX", body)
        self.assertIn("WS_SYSMENU", body)
        self.assertIn("WS_EX_APPWINDOW", body)
        self.assertNotIn("WS_EX_TOOLWINDOW", body)
        self.assertIn("L\"Download complete\"", body)

    def test_file_properties_readonly_edits_autoscroll(self):
        dialogs = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8")
        body = dialogs[dialogs.index("inline LRESULT CALLBACK file_properties_proc"):]
        body = body[:body.index("inline bool ensure_file_properties_class")]
        self.assertIn("ES_READONLY | ES_AUTOHSCROLL", body)
        self.assertGreaterEqual(body.count("ES_READONLY | ES_AUTOHSCROLL"), 2)
        self.assertNotIn("add_edit(hwnd, value, ES_READONLY,", body)
        self.assertNotIn("file_save_to_path(in), ES_READONLY,", body)


if __name__ == "__main__":
    unittest.main()
