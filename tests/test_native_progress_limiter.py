"""Tests for the Speed Limiter tab in the native progress window.

Two layers, mirroring the repo's dialog-test conventions:

* a compile harness (zig c++, -Werror) exercising the pure helpers added to
  native/ui_dialogs2.h: IDM rate formatting, KB/s parsing and the presenter
  fields derived from ProgressSnapshot::speed_limit_bytes;
* source assertions for the Win32 panel literals and the main.cpp wiring,
  because the modeless progress window's modal seams cannot be driven from
  Python.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HEADER = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8",
                                                      errors="replace")
MAIN = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8",
                                               errors="replace")

HARNESS = r"""
#include "ui_dialogs2.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace ui_dialogs2;

void rate_format() {
    // One KB is 1024 bytes, three decimals (IDM notation).
    assert(format_idm_rate(0) == "0 B/sec");
    assert(format_idm_rate(512) == "512 B/sec");
    assert(format_idm_rate(1023) == "1023 B/sec");
    assert(format_idm_rate(1024) == "1.000 KB/sec");
    // 77524 / 1024 = 75.70703125 -> "75.707 KB/sec".
    assert(format_idm_rate(77524) == "75.707 KB/sec");
    assert(format_idm_rate(-5) == "0 B/sec");
}

void kbps_parse() {
    assert(parse_kbps_text("") == 0);
    assert(parse_kbps_text("abc") == 0);
    assert(parse_kbps_text("0") == 0);
    assert(parse_kbps_text("-5") == 0);
    assert(parse_kbps_text("12x") == 0);
    assert(parse_kbps_text("1500") == 1500.0 * 1024.0);
    assert(parse_kbps_text(" 75.707 ") == 75.707 * 1024.0);
    assert(format_kbps_text(0).empty());
    assert(format_kbps_text(1500.0 * 1024.0) == "1500");
    assert(format_kbps_text(77524) == "75.707");
}

void limiter_view() {
    ProgressPresenter presenter;
    ProgressSnapshot snap;
    snap.status = "downloading";
    snap.speed = 77524;
    snap.speed_limit_bytes = 1536.0 * 1024.0;
    ProgressView view = build_progress_view(presenter, snap, 100);
    assert(view.speed_rate_text == "75.707 KB/sec");
    assert(view.speed_limiter_checked);
    assert(view.speed_limit_text == "1536");

    ProgressPresenter unlimited_presenter;
    ProgressSnapshot unlimited;
    unlimited.status = "downloading";
    unlimited.speed = 512;
    ProgressView off = build_progress_view(unlimited_presenter, unlimited, 100);
    assert(off.speed_rate_text == "512 B/sec");
    assert(!off.speed_limiter_checked);
    assert(off.speed_limit_text.empty());

    // The rate/limiter fields participate in the dedup signature.
    ProgressPresenter dedup;
    ProgressSnapshot slow;
    slow.speed = 1024;
    std::string slow_sig = build_progress_view(dedup, slow, 100).signature;
    ProgressSnapshot fast;
    fast.speed = 2048;
    assert(build_progress_view(dedup, fast, 100).signature != slow_sig);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "rate") rate_format();
    else if (name == "kbps") kbps_parse();
    else if (name == "view") limiter_view();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class ProgressLimiterHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-progress-limiter-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "progress_limiter.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "progress_limiter.exe"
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

    def test_idm_rate_format(self):
        self.check("rate")

    def test_kbps_parse_and_format(self):
        self.check("kbps")

    def test_presenter_limiter_fields(self):
        self.check("view")


class ProgressLimiterSourceTests(unittest.TestCase):
    def test_speed_limiter_panel_literals(self):
        for literal in ('L"Use Speed Limiter"',
                        'L"Maximum download speed:"',
                        'L"Remember Speed Limiter settings for this file',
                        'L"Hide tab"', 'L"KBytes/sec"'):
            self.assertGreaterEqual(HEADER.count(literal), 1, literal)
        self.assertIn("EM_SETCUEBANNER", HEADER)
        self.assertIn('L"1500"', HEADER)

    def test_tab_switch_shows_panel(self):
        self.assertIn("progress_apply_tab_visibility(window, page)", HEADER)
        self.assertIn("TabCtrl_DeleteItem(window->tab_strip, index)", HEADER)
        # Page mapping survives both removable tabs in any order.
        self.assertIn("progress_page_for_index(", HEADER)

    def test_main_wiring(self):
        self.assertIn("progress_set_speed_limit", MAIN)
        self.assertIn("set_speed_limit_callback = &progress_set_speed_limit",
                      MAIN)
        self.assertEqual(MAIN.count(
            "snap.speed_limit_bytes = double(row.speed_limit)"), 2)
        self.assertIn("progress_remember_limit", MAIN)
        self.assertIn("native.set_speed_limit(id, 0)", MAIN)


if __name__ == "__main__":
    unittest.main()
