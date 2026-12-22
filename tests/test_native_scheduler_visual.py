"""Source assertions for the Scheduler dialog restyle (IDM reference layouts).

The Scheduler window is a modal Win32 custom window, so (like the other
dialog tests in this repo) the layout is verified by asserting the exact
literals and structure in native/ui_windows.h plus the main.cpp wiring.
"""

import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
UI = (ROOT / "native" / "ui_windows.h").read_text(encoding="utf-8",
                                                 errors="replace")
# The Scheduler dialog section only: the Queues manager keeps its own
# "Files at once" editor and must not be affected by this batch.
_SCHEDULER_START = UI.index("// --- Scheduler dialog")
SCHEDULER = UI[_SCHEDULER_START:UI.index("// --- Queues manager dialog",
                                        _SCHEDULER_START)]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8",
                                               errors="replace")


class SchedulerVisualTests(unittest.TestCase):
    def test_reference_literals_present(self):
        for literal in ('L"One-time downloading"',
                        'L"Periodic synchronization"',
                        'L"Daily / selected days"',
                        'L"Start download on MyDM startup"',
                        'L"Start download at"',
                        'L"Once at"',
                        'L"Daily"',
                        'L"Stop download at"',
                        'L"Number of retries for each file if downloading failed :"',
                        'L"Open the following file when done:"',
                        'L"Exit MyDM when done"',
                        'L"Turn off computer when done"',
                        'L"Force processes to terminate"',
                        'L"Download"',
                        'L"files at the same time"',
                        'L"File Name"',
                        'L"Size"',
                        'L"Status"',
                        'L"Time left"',
                        'L"Start now"',
                        'L"Stop"',
                        'L"Help"',
                        'L"Apply"',
                        'L"Close"',
                        'L"New queue"',
                        'L"Delete"',
                        'L"Queues"'):
            self.assertIn(literal, UI, literal)

    def test_old_labels_removed(self):
        for gone in ("Files at once", "simultaneous downloads",
                     "Start this queue when MyDM starts",
                     "Periodic synchronization (keep completed files)"):
            self.assertNotIn(gone, SCHEDULER, gone)

    def test_stop_date_spins_removed(self):
        for gone in ("kSchStopYear", "kSchStopMonth", "kSchStopDay",
                     "kSchStartYear", "kSchStartMonth", "kSchStartDay"):
            self.assertNotIn(gone, SCHEDULER, gone)

    def test_help_callback_wired(self):
        self.assertIn("std::function<void()> show_help;", UI)
        self.assertIn("if (state->input.show_help) state->input.show_help();",
                      UI)
        self.assertIn("input.show_help", MAIN)
        self.assertIn("HelpTopicId::scheduler_queues", MAIN)

    def test_tree_uses_plain_queue_names(self):
        # Both the in-place label update and the tree rebuild pass plain=true.
        self.assertGreaterEqual(UI.count("queue.running, true)"), 2)
        self.assertNotIn("queue.running) +", UI)

    def test_files_list_columns_order(self):
        position = 0
        for column in ('L"File Name"', 'L"Size"', 'L"Status"', 'L"Time left"'):
            found = SCHEDULER.index(column, position)
            self.assertGreaterEqual(found, position, column)
            position = found

    def test_bottom_bar_layout(self):
        # Start/Stop moved out of the top row into the bottom bar.
        top_start = UI.index('L"Start now"')
        self.assertGreater(top_start, UI.index("// Bottom bar"))
        self.assertIn("kSchHelp", UI)

    def test_time_left_filled_from_samples(self):
        self.assertIn("app->samples.at(job_id).rate", MAIN)
        self.assertIn("ui_dialogs2::format_eta_display(seconds)", MAIN)


if __name__ == "__main__":
    unittest.main()
