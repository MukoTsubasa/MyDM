"""Tests for queue-level completion actions and Scheduler run-button polish.

* a zig compile harness (-Werror) exercises the pure schedule-json extras
  helpers added to native/queue_persistence.h (parse + splice round-trip,
  absent/invalid values);
* source assertions cover the Scheduler panel literals, the four persisted
  keys, and the queue-drain marker wiring in main.cpp.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8",
                                               errors="replace")
UI = (ROOT / "native" / "ui_windows.h").read_text(encoding="utf-8",
                                                 errors="replace")
QUEUE = (ROOT / "native" / "queue_persistence.h").read_text(
    encoding="utf-8", errors="replace")

HARNESS = r"""
#include "queue_persistence.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace queue_persistence;

void extras_parse() {
    CompletionExtras extras;
    // Absent keys keep the defaults.
    Json absent;
    assert(JsonParser("{\"enabled\":true}").parse(absent));
    assert(parse_completion_extras(absent, extras));
    assert(!extras.exit_when_done && extras.power_when_done.empty() &&
           !extras.force_terminate && extras.open_file_when_done.empty());
    // Enabled keys.
    Json enabled;
    assert(JsonParser("{\"exit_when_done\":true,"
                      "\"power_when_done\":\"sleep\","
                      "\"force_terminate\":true,"
                      "\"open_file_when_done\":\"C:\\\\DL\\\\a.mp4\"}").parse(enabled));
    assert(parse_completion_extras(enabled, extras));
    assert(extras.exit_when_done && extras.power_when_done == "sleep" &&
           extras.force_terminate &&
           extras.open_file_when_done == "C:\\DL\\a.mp4");
    // Wrongly typed values and unknown power names are ignored.
    Json invalid;
    assert(JsonParser("{\"exit_when_done\":\"yes\","
                      "\"power_when_done\":\"melt\","
                      "\"force_terminate\":1,"
                      "\"open_file_when_done\":7}").parse(invalid));
    assert(parse_completion_extras(invalid, extras));
    assert(!extras.exit_when_done && extras.power_when_done.empty() &&
           !extras.force_terminate && extras.open_file_when_done.empty());
    // Non-object root reports false and keeps defaults.
    Json array;
    assert(JsonParser("[1,2]").parse(array));
    assert(!parse_completion_extras(array, extras));
}

void extras_splice() {
    CompletionExtras extras;
    extras.exit_when_done = true;
    extras.power_when_done = "shutdown";
    extras.force_terminate = true;
    extras.open_file_when_done = "C:\\DL\\a.mp4";
    std::string merged =
        splice_completion_extras("{\"enabled\":false}", extras);
    Json root;
    assert(JsonParser(merged).parse(root));
    CompletionExtras parsed;
    assert(parse_completion_extras(root, parsed));
    assert(parsed.exit_when_done && parsed.power_when_done == "shutdown" &&
           parsed.force_terminate &&
           parsed.open_file_when_done == "C:\\DL\\a.mp4");
    // Nothing set: text unchanged.
    assert(splice_completion_extras("{\"enabled\":false}", {}) ==
           "{\"enabled\":false}");
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "parse") extras_parse();
    else if (name == "splice") extras_splice();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class QueueCompletionHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-queue-completion-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "queue_completion.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "queue_completion.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe)],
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

    def test_parse_absent_enabled_invalid(self):
        self.check("parse")

    def test_splice_round_trip(self):
        self.check("splice")


class QueueCompletionSourceTests(unittest.TestCase):
    def test_schedule_json_keys_wired(self):
        for key in ("exit_when_done", "power_when_done", "force_terminate",
                    "open_file_when_done"):
            self.assertIn('\\"' + key + '\\"', MAIN, key)
        # Parsing helper lives in queue_persistence.h and is used by the
        # scheduler input builder.
        self.assertIn("parse_completion_extras", QUEUE)
        self.assertIn("parse_completion_extras", MAIN)
        self.assertIn("splice_completion_extras", QUEUE)

    def test_scheduler_panel_literals(self):
        for literal in ('L"Open the following file when done:"',
                        'L"Exit MyDM when done"',
                        'L"Turn off computer when done"',
                        'L"Force processes to terminate"'):
            self.assertEqual(UI.count(literal), 1, literal)
        self.assertIn("GetOpenFileNameW", UI)
        self.assertIn("kSchOpenFileBrowse", UI)
        self.assertIn("kSchPowerCombo", UI)

    def test_run_buttons_follow_running_flag(self):
        self.assertIn("scheduler_update_run_buttons", UI)
        self.assertIn("EnableWindow(state->btn_start", UI)
        self.assertIn("EnableWindow(state->btn_stop", UI)

    def test_queue_drain_marker(self):
        self.assertIn("queue_drain_candidate", MAIN)
        self.assertIn("queue_active_count", MAIN)
        self.assertIn("take_setting", MAIN)
        # The marker is cleared once at startup so a crash cannot power off
        # the machine at the next launch.
        self.assertIn('native.setting("queue_drain_candidate")', MAIN)
        self.assertIn('native.set_setting("queue_drain_candidate", L"")', MAIN)


if __name__ == "__main__":
    unittest.main()
