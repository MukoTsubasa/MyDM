"""Add URL preview probe and File Info size probe UI parity tests.

Source-level checks pin the Add URL dialog behaviour in native/main.cpp:
the preview worker is detached (closing the dialog never blocks on slow
network I/O), stale results are generation-guarded, the size label resets
on edit like app/main.py:251-255, and Add starts manually (request_start +
manual_start_job, ignoring queue/global limits and not occupying a slot)
instead of App::start.

The compiled harness exercises the File Info dialog's nonblocking size
poll (app/main.py:464-499): a caller-owned worker result is picked up by
the dialog timer and rendered, without the dialog touching the network.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"

HARNESS = r"""
#include "ui_dialogs.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace ui_dialogs;

void probe_timer_updates_size() {
    using namespace ui_dialogs::detail;
    assert(ensure_file_info_class());
    FileInfoState state;
    state.input.fields.url = "https://example.org/v.mp4";
    state.input.fields.filename = "v.mp4";
    state.input.fields.dest_path = "C:\\DL\\v.mp4";
    state.input.fields.category = "Video";
    state.input.fields.queue = "Default";
    bool ready = false;
    int polls = 0;
    std::int64_t pending = 2048;
    state.input.poll_probed_size = [&](std::int64_t& bytes) {
        ++polls;
        if (!ready) return false;  // worker still running
        bytes = pending;
        return true;
    };
    HWND dialog = CreateWindowExW(
        0, L"MyDMNativeFileInfoDialog", L"size probe",
        WS_POPUPWINDOW | WS_DLGFRAME, 0, 0, 680, 250, nullptr, nullptr,
        GetModuleHandleW(nullptr), &state);
    assert(dialog);
    HWND size = GetDlgItem(dialog, kInfoSize);
    assert(size);
    SendMessageW(dialog, WM_TIMER, kInfoProbeTimer, 0);
    assert(polls == 1);
    assert(edit_text(size) == L"\x2014");  // unchanged while running
    ready = true;
    SendMessageW(dialog, WM_TIMER, kInfoProbeTimer, 0);
    assert(polls == 2);
    assert(edit_text(size) == L"2.00 KB");
    // Unknown size (0) renders the em dash, like Python format_size(size).
    pending = 0;
    SendMessageW(dialog, WM_TIMER, kInfoProbeTimer, 0);
    assert(polls == 3);
    assert(edit_text(size) == L"\x2014");
    DestroyWindow(dialog);
}

void no_poll_keeps_em_dash() {
    using namespace ui_dialogs::detail;
    assert(ensure_file_info_class());
    FileInfoState state;
    state.input.fields.url = "https://example.org/v.mp4";
    state.input.fields.filename = "v.mp4";
    state.input.fields.dest_path = "C:\\DL\\v.mp4";
    HWND dialog = CreateWindowExW(
        0, L"MyDMNativeFileInfoDialog", L"no probe",
        WS_POPUPWINDOW | WS_DLGFRAME, 0, 0, 680, 250, nullptr, nullptr,
        GetModuleHandleW(nullptr), &state);
    assert(dialog);
    assert(state.size_label);
    assert(edit_text(state.size_label) == L"\x2014");
    SendMessageW(dialog, WM_TIMER, kInfoProbeTimer, 0);  // no poll: no-op
    assert(edit_text(state.size_label) == L"\x2014");
    DestroyWindow(dialog);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "probe_timer") probe_timer_updates_size();
    else if (name == "no_poll") no_poll_keeps_em_dash();
    else return 2;
    std::cout << "ok\n";
    return 0;
}
"""


class AddLinkSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = MAIN.read_text(encoding="utf-8")
        cls.add_link = text[text.index("struct AddLinkProbe"):
                           text.index("void open_add_link")]
        cls.submit = text[text.index("void submit_link("):
                          text.index("LRESULT CALLBACK add_link_proc")]
        cls.file_info = text[text.index("AwaitingPromptOutcome prompt_awaiting_file_info_row"):
                             text.index("bool read_system_proxy")]

    def test_probe_worker_is_detached_never_joined(self):
        self.assertIn(".detach()", self.add_link)
        self.assertNotIn(".join()", self.add_link)

    def test_probe_result_is_generation_guarded(self):
        self.assertIn("probe->generation != generation", self.add_link)
        self.assertIn("probe->abandoned = true", self.add_link)
        self.assertIn("WM_LINK_PROBED", self.add_link)
        self.assertIn(
            "static_cast<unsigned long long>(lparam) != state->generation",
            self.add_link)

    def test_stale_preview_resets_on_edit(self):
        self.assertIn("reset_link_preview(state)", self.add_link)
        self.assertIn(r'L"Size: \u2014"', self.add_link)

    def test_add_only_queues_without_queue_admission_or_start(self):
        self.assertNotIn("store.request_start(id)", self.submit)
        self.assertIn('store.update(id, "queued", 0, 0)', self.submit)
        self.assertNotIn("app->start(id)", self.submit)
        self.assertNotIn("manual_start_job(app, id)", self.submit)
        # Adding to any queue, including Default, does not use a queue
        # override, advance the scheduler, or flip a stopped queue's flag.
        self.assertNotIn("resume_override", self.submit)
        self.assertNotIn("advance_queue(app)", self.submit)
        self.assertNotIn("apply_manual_queue_state", self.submit)
        self.assertNotIn("save_queue", self.submit)
        self.assertIn("row.direct = false;", self.submit)

    def test_file_info_size_probe_runs_on_worker(self):
        self.assertIn("run_probe_callback", self.file_info)
        self.assertIn("poll_probed_size", self.file_info)
        self.assertIn("detach()", self.file_info)
        # The network probe is launched from the worker lambda, before the
        # modal dialog is shown, so the UI thread never blocks on it.
        self.assertLess(self.file_info.index("std::thread"),
                        self.file_info.index("probe_size_authenticated("))
        self.assertLess(self.file_info.index("std::thread"),
                        self.file_info.index("show_file_info_dialog("))


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class FileInfoProbeTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-parity-ui-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "probe.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "probe.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe), "-lcomdlg32", "-lgdi32",
             "-luser32"],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario], capture_output=True,
            text=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_probe_timer_updates_size_label(self):
        self.check("probe_timer")

    def test_no_poll_leaves_em_dash(self):
        self.check("no_poll")


if __name__ == "__main__":
    unittest.main()
