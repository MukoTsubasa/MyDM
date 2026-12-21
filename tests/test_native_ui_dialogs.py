"""Compile-only tests for native/ui_dialogs.h Win32 dialog implementations.

Compiles a TU including ui_dialogs.h with zig c++ -std=c++17/-Werror and
asserts the API signatures/entry points exist by taking function pointers.
No real windows are opened: show_* functions are never called, only the
pure display-builder/sanitizer helpers are exercised. Mirrors the live
Python flows DuplicateDialog (app/main.py:518-553) and FileInfoDialog
(app/main.py:332-515, flow 2884-2936); decision semantics themselves are
covered by tests/test_native_ui_parity.py.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "ui_dialogs.h"
#include <cassert>
#include <iostream>
#include <string>
#include <type_traits>

using namespace ui_dialogs;

// Entry-point signatures (function pointers; dialogs are never opened).
using DuplicateInputFn =
    ui_parity::DuplicateChoice (*)(HWND, const DuplicateDialogInput&);
using DuplicateDecisionFn =
    ui_parity::DuplicateChoice (*)(HWND, const ui_parity::DuplicateDecision&);
using FileInfoInputFn = FileInfoDialogResult (*)(HWND, const FileInfoDialogInput&);
using FileInfoDecisionFn =
    FileInfoDialogResult (*)(HWND, const ui_parity::CapturePromptDecision&,
                             const std::vector<std::string>&,
                             const std::vector<std::string>&);
static_assert(std::is_same_v<DuplicateInputFn, DuplicateInputFn>);
static_assert(std::is_same_v<FileInfoInputFn, FileInfoInputFn>);
DuplicateInputFn const dup_input_fn =
    static_cast<DuplicateInputFn>(&show_duplicate_dialog);
DuplicateDecisionFn const dup_decision_fn =
    static_cast<DuplicateDecisionFn>(&show_duplicate_dialog);
FileInfoInputFn const file_info_input_fn =
    static_cast<FileInfoInputFn>(&show_file_info_dialog);
FileInfoDecisionFn const file_info_decision_fn =
    static_cast<FileInfoDecisionFn>(&show_file_info_dialog);

void format_size_cases() {
    assert(format_size_display(0) == "0 B");
    assert(format_size_display(-5) == "0 B");
    assert(format_size_display(512) == "512 B");
    assert(format_size_display(2048) == "2.00 KB");
    assert(format_size_display(3 * 1024 * 1024) == "3.00 MB");
}

ui_parity::DuplicateDecision sample_decision() {
    std::vector<ui_parity::ExistingDownload> rows = {
        {1, "https://a.org/movie.mp4", "movie.mp4", "C:\\DL\\movie.mp4", "",
         "completed", "https://page.example/watch", 2048},
        {2, "https://b.org/movie.mp4", "Movie.MP4", "", "c:/dl/",
         "downloading", "", 0},
    };
    ui_parity::DuplicateCandidate c;
    c.url = "https://a.org/movie.mp4/";
    c.filename = "movie.mp4";
    c.dest_dir = "C:\\dl";
    return ui_parity::classify_duplicate(rows, c, true);
}

void duplicate_input_builder() {
    auto d = sample_decision();
    assert(d.prompt_required && d.same_url);
    auto in = make_duplicate_dialog_input(d);
    assert(in.same_url);
    assert(in.existing.size() == 2);
    assert(in.existing[0].filename == "movie.mp4");
    assert(in.existing[0].path == "C:\\DL\\movie.mp4");
    assert(in.existing[0].size_display == "2.00 KB");
    assert(in.existing[0].source_url == "https://page.example/watch");
    assert(in.existing[0].date_display.empty());  // no date fact in model
    assert(in.existing[1].path == "C:\\dl\\Movie.MP4");
    assert(in.candidate_filename == "movie.mp4");
    assert(!in.suggested_numbered_filename.empty());
    assert(in.suggested_numbered_filename != in.candidate_filename);

    // Hand-built rows carry caller-formatted date strings through untouched.
    DuplicateDialogInput manual;
    manual.existing.push_back({"a.mp4", "C:\\DL\\a.mp4", "2026-01-02 03:04",
                               "1.00 KB", "https://src/", "paused"});
    manual.candidate_filename = "a.mp4";
    assert(manual.existing[0].date_display == "2026-01-02 03:04");
}

void cookie_sanitization() {
    // Even if a caller stuffs credentials into PromptFields by hand, the
    // dialog builders/collectors strip them; only the bool survives.
    ui_parity::PromptFields f;
    f.safe_headers = {{"cookie", "session=secret"},
                      {"authorization", "Bearer secret"},
                      {"proxy-authorization", "Basic secret"},
                      {"user-agent", "BrowserUA"}};
    f.has_dedicated_cookies = true;
    auto clean = sanitized_edited_fields(f);
    assert(clean.safe_headers.size() == 1);
    assert(clean.safe_headers.count("user-agent") == 1);
    assert(clean.has_dedicated_cookies);
    for (const auto& kv : clean.safe_headers)
        assert(kv.second.find("secret") == std::string::npos);
}

ui_parity::CapturePromptDecision sample_prompt_decision() {
    ui_parity::CaptureForPrompt c;
    c.url = "https://cdn.example.org/v.mp4";
    c.filename = "My Video?.mp4";
    c.source_url = "https://page.example/watch";
    c.referer = "https://page.example/watch";
    c.category = "General";
    c.queue = "Fast";
    c.request_headers = {{"Cookie", "session=secret"},
                         {"User-Agent", "BrowserUA"}};
    c.has_dedicated_cookies = true;
    ui_parity::CapturePromptSettings s;
    s.download_dir = "C:\\DL";
    s.show_queue_panel = true;
    return ui_parity::decide_capture_prompt(
        c, s, ui_parity::CaptureChannel::file_info, "C:\\DL", "Music");
}

void file_info_input_builder() {
    auto d = sample_prompt_decision();
    assert(d.action == ui_parity::CapturePromptAction::prompt_required);
    auto in = make_file_info_dialog_input(
        d, {"General", "Video", "Music"}, {"Default", "Fast"}, true);
    assert(in.fields.filename == "My Video_.mp4");
    assert(in.fields.dest_path == "C:\\DL\\My Video_.mp4");
    assert(in.fields.category == "Music");
    assert(in.show_queue_panel);
    assert(in.queue_visible && in.queue_editable);
    assert(in.fields.queue == "Fast");
    assert(in.remember_visible && !in.remember_checked);
    assert(in.has_dedicated_cookies);  // boolean only
    assert(in.fields.safe_headers.count("cookie") == 0);
    assert(in.size_display.empty());  // no size fact supplied

    // Queue panel off: model forces Default/not-editable; builder mirrors.
    ui_parity::CapturePromptSettings off;
    off.download_dir = "C:\\DL";
    ui_parity::CaptureForPrompt c;
    c.url = "https://cdn.example.org/v.mp4";
    c.filename = "v.mp4";
    c.has_file_size = true;
    c.file_size = 2048;
    auto d2 = ui_parity::decide_capture_prompt(
        c, off, ui_parity::CaptureChannel::file_info, "C:\\DL", "General");
    auto in2 = make_file_info_dialog_input(d2);
    assert(!in2.queue_visible && !in2.queue_editable);
    assert(!in2.show_queue_panel);
    assert(in2.fields.queue == "Default");
    assert(in2.size_display == "2.00 KB");

    // Folder resolver + caption/save-as helpers (Python _folder/_update_path).
    FileInfoDialogInput resolved = in;
    resolved.folder_for_category =
        [](const std::string& cat) {
            return cat == "Music" ? "C:\\Music" : "C:\\DL";
        };
    assert(file_info_folder_for(resolved, "Music") == "C:\\Music");
    assert(file_info_folder_for(resolved, "Video") == "C:\\DL");
    FileInfoDialogInput plain = in;
    plain.folder_for_category = nullptr;
    assert(file_info_folder_for(plain, "Music") == "C:\\DL");
    assert(remember_caption_for("Music") ==
           "Remember this path for \xE2\x80\x9CMusic\xE2\x80\x9D category");
    assert(file_info_save_as_for("C:\\DL", "v.mp4") == "C:\\DL\\v.mp4");
    assert(file_info_save_as_for("C:\\DL", "") == "C:\\DL\\download.mp4");

    // Panel visibility is keyed to show_queue_panel, not queue_editable:
    // panel off in the decision, on in the builder -> shown, queue Default.
    auto decoupled = make_file_info_dialog_input(d2, {}, {}, true);
    assert(decoupled.show_queue_panel);
    assert(decoupled.fields.queue == "Default");
}

void file_info_acceptance_mapping() {
    auto d = sample_prompt_decision();
    FileInfoDialogResult r;
    r.edited = d.fields;
    r.edited.filename = "Renamed.mp4";
    r.edited.dest_path = "D:\\Movies\\Renamed.mp4";
    r.edited.description = "  trimmed  ";

    r.choice = ui_parity::CapturePromptChoice::start;
    r.remember_checked = true;
    auto started = file_info_acceptance(d, r);
    assert(started.proceed && started.start_now && !started.paused);
    assert(started.final_filename == "Renamed.mp4");
    assert(started.dest_dir == "D:\\Movies");
    assert(started.description == "trimmed");
    assert(started.remember_category_path);
    assert(started.has_dedicated_cookies);
    assert(started.headers_to_replay.count("cookie") == 0);

    r.choice = ui_parity::CapturePromptChoice::later;
    r.remember_checked = false;
    auto later = file_info_acceptance(d, r);
    assert(later.proceed && later.paused && !later.start_now);
    assert(!later.remember_category_path);

    r.choice = ui_parity::CapturePromptChoice::cancel;
    auto cancelled = file_info_acceptance(d, r);
    assert(!cancelled.proceed);
}

int main(int argc, char** argv) {
    assert(dup_input_fn && dup_decision_fn && file_info_input_fn &&
           file_info_decision_fn);
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "format_size") format_size_cases();
    else if (name == "duplicate_input") duplicate_input_builder();
    else if (name == "cookie_sanitization") cookie_sanitization();
    else if (name == "file_info_input") file_info_input_builder();
    else if (name == "file_info_acceptance") file_info_acceptance_mapping();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUiDialogsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-ui-dialogs-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "dialogs.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "dialogs.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe), "-lcomdlg32"],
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

    def test_format_size_display(self):
        self.check("format_size")

    def test_duplicate_input_builder(self):
        self.check("duplicate_input")

    def test_credentials_are_boolean_only_and_sanitized(self):
        self.check("cookie_sanitization")

    def test_file_info_input_builder(self):
        self.check("file_info_input")

    def test_file_info_acceptance_mapping(self):
        self.check("file_info_acceptance")

    def test_file_info_is_an_independent_taskbar_window(self):
        text = (ROOT / "native" / "ui_dialogs.h").read_text(encoding="utf-8")
        begin = text.index(
            "inline FileInfoDialogResult show_file_info_dialog(\n"
            "        HWND parent, const FileInfoDialogInput& input)")
        body = text[begin:text.index(
            "inline FileInfoDialogResult show_file_info_dialog(", begin + 10)]
        # Same independent-window rule as Download status: own taskbar
        # button, no owner that would keep it above the main GUI.
        self.assertIn("WS_EX_APPWINDOW", body)
        self.assertIn('L"MyDMNativeFileInfoDialog"', body)
        self.assertIn("nullptr, nullptr, GetModuleHandleW", body)
        self.assertIn("detail::run_modal(parent, dialog, false)", body)
        # Placement still uses the main window (and falls back to the
        # monitor when it is minimized).
        self.assertIn("detail::centered_position(parent,", body)

    def test_header_structure_no_store_no_messagebox(self):
        text = (ROOT / "native" / "ui_dialogs.h").read_text(encoding="utf-8")
        low = text.lower()
        # Custom modal windows following the prompt_proc pattern.
        for needle in ("mydmnativeduplicatedialog", "mydmnativefileinfodialog",
                       "postquitmessage", "enablewindow(parent, false)",
                       "enablewindow(parent, true)", "wm_close",
                       "isdialogmessagew", "registerclassw"):
            self.assertIn(needle, low)
        for banned in ("messageboxw(", "sqlite3", "store::", "winhttp"):
            self.assertNotIn(banned, low)
        # Buttons mirror the Python dialogs.
        for label in ("Overwrite", "Use numbered name", "Cancel",
                      "Start Download", "Download Later"):
            self.assertIn(label, text)
        # No representable credential string fields; boolean only.
        self.assertIn("bool has_dedicated_cookies", text)
        self.assertNotIn("std::string cookies", low)
        self.assertNotIn("cookie_header", low)


if __name__ == "__main__":
    unittest.main()
