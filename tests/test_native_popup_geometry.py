"""Compile-and-run tests for native/popup_geometry.h completion placement.

Pure integer math: no windows are opened. Covers 96/144/192 DPI, a
negative-coordinate secondary monitor, stacking around the center and
clamping to a tiny work area. Source invariants pin the completion popup to
the per-monitor helper (not the old system-DPI fit(..., 96)) and File
Info/progress activation to the shared owned-window helper.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "popup_geometry.h"
#include <cassert>
#include <iostream>

using popup_geometry::Placement;
using popup_geometry::WorkArea;

static void assert_inside(const Placement& p, const WorkArea& w) {
    assert(p.x >= w.left && p.y >= w.top);
    assert(p.x + p.width <= w.right && p.y + p.height <= w.bottom);
}

int main() {
    const WorkArea primary{0, 0, 1920, 1040};
    // 96 DPI: exact design size, exact centering.
    Placement p96 = completion_popup(primary, 96, 0);
    assert(p96.width == 480 && p96.height == 265);
    assert(p96.x == (1920 - 480) / 2 && p96.y == (1040 - 265) / 2);
    // 144 DPI: 1.5x size, still centered.
    Placement p144 = completion_popup(primary, 144, 0);
    assert(p144.width == 720 && p144.height == 398);
    assert(p144.x == (1920 - 720) / 2 && p144.y == (1040 - 398) / 2);
    // 192 DPI: 2x size.
    Placement p192 = completion_popup(primary, 192, 0);
    assert(p192.width == 960 && p192.height == 530);
    assert(p192.x == (1920 - 960) / 2 && p192.y == (1040 - 530) / 2);
    // Negative-coordinate secondary monitor (left of the primary).
    const WorkArea left{-1920, -200, 0, 880};
    Placement secondary = completion_popup(left, 144, 0);
    assert(secondary.width == 720 && secondary.height == 398);
    assert(secondary.x == -1920 + (1920 - 720) / 2);
    assert(secondary.y == -200 + (1080 - 398) / 2);
    assert_inside(secondary, left);
    // Stacked popups offset around the center but never leave the work area.
    Placement first = completion_popup(primary, 144, 0);
    Placement second = completion_popup(primary, 144, 1);
    Placement third = completion_popup(primary, 144, 2);
    assert(second.x < first.x && second.y < first.y);
    assert(third.x > first.x && third.y > first.y);
    for (int stacked = 0; stacked < 16; ++stacked)
        assert_inside(completion_popup(primary, 144, stacked), primary);
    // Tiny work area: clamped to its origin, never negative.
    const WorkArea tiny{0, 0, 320, 200};
    Placement clamped = completion_popup(tiny, 192, 3);
    assert(clamped.x == 0 && clamped.y == 0);
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativePopupGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-popup-geometry-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "placement.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "placement.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-I", str(ROOT / "native"), str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def test_placement_96_144_192_and_secondary_monitor(self):
        result = subprocess.run([str(self.exe)], capture_output=True,
                                text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


class NativePopupSourceTests(unittest.TestCase):
    def test_completion_uses_per_monitor_placement(self):
        main = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        self.assertIn("popup_geometry::completion_popup(", main)
        self.assertNotIn("dialog_layout::fit(popup, nullptr, 480, 265, 96)", main)
        # The stacked Address / "The file saved as" rows need a taller
        # client than the original 265 (completion-popup layout parity).
        self.assertIn("dialog_layout::fit(popup, nullptr, 480, 285, dpi)", main)

    def test_file_info_and_progress_share_activation(self):
        dialogs = (ROOT / "native" / "ui_dialogs.h").read_text(encoding="utf-8")
        dialogs2 = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8")
        self.assertIn("activate_owned_window(dialog)", dialogs)
        self.assertIn("activate_owned_window(dialog)", dialogs2)
        self.assertIn("activate_owned_window(window.hwnd)", dialogs2)
        # Owned top-level windows, never children of the main GUI.
        self.assertIn("kProgressStyle = WS_POPUPWINDOW", dialogs2)
        progress_style = dialogs2.split("kProgressStyle =", 1)[1].split(";", 1)[0]
        # Parent full-client fills must not paint over child controls.
        self.assertIn("WS_CLIPCHILDREN", progress_style)
        self.assertIn('L"MyDMNativeFileInfoDialog"', dialogs)
        # Modeless progress keeps the main window enabled.
        show = dialogs2.split("inline bool show_progress_dialog", 1)[1]
        show = show.split("// Feed one tick", 1)[0]
        self.assertNotIn("EnableWindow(parent, FALSE)", show)


if __name__ == "__main__":
    unittest.main()
