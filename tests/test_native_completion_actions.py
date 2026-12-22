"""Tests for native/completion_actions.h and the "Options on completion" tab.

* a zig compile harness (-Werror) exercises the pure action helpers and the
  tab-index -> page mapping that keeps working when both extra progress tabs
  are hidden in any order;
* source assertions cover the Win32 panel literals and the main.cpp wiring
  (persistence columns, deferred timer, real exit path), because the
  modeless progress window cannot be driven from Python.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8",
                                               errors="replace")
HEADER = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8",
                                                      errors="replace")

HARNESS = r"""
#include "completion_actions.h"
#include "ui_dialogs2.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace completion_actions;

void power_names() {
    assert(std::wstring(power_action_name(PowerAction::none)).empty());
    assert(std::wstring(power_action_name(PowerAction::shutdown)) ==
           L"shutdown");
    assert(std::wstring(power_action_name(PowerAction::sleep)) == L"sleep");
    assert(std::wstring(power_action_name(PowerAction::hibernate)) ==
           L"hibernate");
    for (PowerAction action : {PowerAction::none, PowerAction::shutdown,
                               PowerAction::sleep, PowerAction::hibernate})
        assert(power_action_from_name(power_action_name(action)) == action);
    assert(power_action_from_name(L"bogus") == PowerAction::none);
    assert(power_action_from_name(L"") == PowerAction::none);
}

void actions() {
    CompletionOptions options;
    assert(!any_action(options));
    assert(describe_action(options).empty());
    options.exit_app = true;
    assert(any_action(options));
    assert(describe_action(options) == L"Exiting MyDM when downloads finish");
    options = {};
    options.power = PowerAction::shutdown;
    assert(describe_action(options) == L"Shutting down when downloads finish");
    options.power = PowerAction::sleep;
    assert(describe_action(options) == L"Sleeping when downloads finish");
    options.power = PowerAction::hibernate;
    assert(describe_action(options) == L"Hibernating when downloads finish");
    options = {};
    options.open_file = L"C:\\DL\\movie.mp4";
    assert(any_action(options));
    assert(describe_action(options) ==
           L"Opening C:\\DL\\movie.mp4 when this download finishes");
    // Exit wins over open, power wins over both.
    options.exit_app = true;
    assert(describe_action(options) == L"Exiting MyDM when downloads finish");
    options.power = PowerAction::shutdown;
    assert(describe_action(options) == L"Shutting down when downloads finish");
}

void page_mapping() {
    using ui_dialogs2::detail::progress_page_for_index;
    // Nothing hidden.
    assert(progress_page_for_index(0, false, false) == 0);
    assert(progress_page_for_index(1, false, false) == 1);
    assert(progress_page_for_index(2, false, false) == 2);
    // Speed Limiter hidden first: [Download status, Options on completion].
    assert(progress_page_for_index(1, true, false) == 2);
    // Options on completion hidden first: [Download status, Speed Limiter].
    assert(progress_page_for_index(1, false, true) == 1);
    assert(progress_page_for_index(0, false, true) == 0);
    // Both hidden: only Download status remains.
    assert(progress_page_for_index(0, true, true) == 0);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "power") power_names();
    else if (name == "actions") actions();
    else if (name == "pages") page_mapping();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class CompletionActionsHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-completion-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "completion.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "completion.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe),
             "-lcomdlg32", "-lcomctl32", "-lgdi32"],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario], capture_output=True, text=True,
            timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_power_action_names_round_trip(self):
        self.check("power")

    def test_any_and_describe_action(self):
        self.check("actions")

    def test_tab_index_page_mapping(self):
        self.check("pages")


class CompletionSourceTests(unittest.TestCase):
    def test_persistence_columns(self):
        for column in ("complete_show_dialog", "complete_exit_app",
                       "complete_power", "complete_force",
                       "complete_open_file"):
            # ALTER TABLE migration + SELECT list + row read (and update for
            # most of them).
            self.assertGreaterEqual(MAIN.count(column), 3, column)

    def test_deferred_action_wiring(self):
        self.assertIn("set_completion_options", MAIN)
        self.assertIn("kCompletionActionTimer", MAIN)
        self.assertIn("run_pending_completion_action", MAIN)
        self.assertIn("exit_application", MAIN)
        self.assertIn("active_download_count", MAIN)
        self.assertIn("set_completion_callback = &progress_set_completion", MAIN)

    def test_options_panel_literals(self):
        for literal in ('L"Exit MyDM when done"',
                        'L"Turn off computer when done"',
                        'L"Force processes to terminate"',
                        'L"Show download complete dialog"',
                        'L"Save To:"'):
            self.assertIn(literal, HEADER)
        self.assertGreaterEqual(HEADER.count('L"Hide tab"'), 2)
        self.assertIn("kProgOptionsHide", HEADER)
        self.assertIn("progress_hide_tab(window, id == kProgSpeedHide ? 1 : 2)",
                      HEADER)


if __name__ == "__main__":
    unittest.main()
