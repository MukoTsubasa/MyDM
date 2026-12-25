"""Native/ui_windows.h Win32 dialog layout and behavior tests.

Compiles a TU including ui_windows.h with zig c++ -std=c++17/-Werror and
asserts the API signatures/entry points exist by taking function pointers.
The layout scenario creates hidden windows without a modal loop. The
pure helpers cover options collect/validate mapping against
app/dialogs.py:353-396, exact schedule_json text against the schema
main.cpp schedule_active parses, scheduler section-aware reorder, and
the queues manager Default protections from dialogs.py/state.py.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "ui_windows.h"
#include <cassert>
#include <iostream>
#include <string>
#include <type_traits>

using namespace ui_windows;

// Entry-point signatures (function pointers; dialogs are never opened).
using OptionsFn = OptionsDialogResult (*)(HWND, const OptionsWindowInput&);
using SchedulerFn = SchedulerDialogResult (*)(HWND, const SchedulerDialogInput&);
using QueuesFn = QueuesManagerResult (*)(HWND, const QueuesManagerInput&);
OptionsFn const options_fn = static_cast<OptionsFn>(&show_options_dialog);
SchedulerFn const scheduler_fn = static_cast<SchedulerFn>(&show_scheduler_dialog);
QueuesFn const queues_fn = static_cast<QueuesFn>(&show_queues_manager_dialog);

// Parse schedule_json the way main.cpp schedule_active (3645-3697) does
// for the once branch, to prove builder output is in the native schema.
bool native_once_active_window(const std::string& text, double& start,
                               double& stop) {
    Json root;
    if (!JsonParser(text).parse(root)) return false;
    const Json* en = root.get("enabled");
    if (en && en->type == Json::Type::boolean && en->text == "false")
        return false;  // schedule_active returns true here; flagged below
    if (root.string("mode") != "once") return false;
    auto number = [&](const char* key) {
        const Json* v = root.get(key);
        return v ? std::strtod(v->text.c_str(), nullptr) : 0.0;
    };
    start = number("start_at");
    stop = number("stop_at");
    return true;
}

void tab_names_exact() {
    const auto& names = options_tab_names();
    assert(names.size() == 8);
    const char* want[] = {"General", "File Types", "Connection", "Save To",
                          "Downloads", "HTTP Proxy", "Site Logins", "Sounds"};
    for (size_t i = 0; i < names.size(); ++i) assert(std::string(names[i]) == want[i]);
}

void options_round_trip_and_collect() {
    // Values -> model -> validation (Python _ok semantics).
    OptionsWindowValues v;
    v.download_dir = " C:\\DL ";
    v.temp_dir = "C:\\DL\\.parts";
    v.threads_text = "99";            // clamps to 32 (warning, not error)
    v.max_concurrent_text = "4";
    v.global_speed_kb_text = "512";   // -> 524288 bytes (KB/s * 1024)
    v.per_job_speed_kb_text = "128";
    v.speed_limiter_on = true;
    v.host_threads_text = "Example.COM=99\nbadline\nx.org=abc\ny.org=2\n";
    v.proxy_url = "proxy.example:8080";
    v.proxy_bypass = "localhost; 127.0.0.1";
    v.manual_user_agent = "  TestUA/1.0  ";
    v.theme = "light";
    v.progress_view = "minimized";
    v.categories_json = "[{\"name\":\"Video\",\"extensions\":\"mp4 mkv\"}]";
    v.show_file_info = false;
    v.show_queue_panel = true;
    v.show_completion_notification = false;
    v.ignore_last_modified = true;
    v.launch_on_startup = true;
    v.allowed_extensions = "mp4 zip";
    v.blocked_sites = "*.bad.example";
    v.blocked_urls = "*ads*";
    v.remember_category = false;
    v.server_file_date = true;
    v.sound_completed = "C:\\snd\\done.wav";
    v.site_logins = {{"https://a.example", "alice"}};

    OptionsWindowInput in;
    ui_parity::OptionsResult result;
    std::string error;
    assert(collect_and_validate_options(v, in, result, error));
    const auto& p = in.parity;
    assert(p.download_dir == "C:\\DL");
    assert(p.temp_dir == "C:\\DL\\.parts");
    assert(p.temp_dir_required);  // Python Options OK refuses empty temp
    assert(p.threads && *p.threads == 99);  // input keeps raw value
    assert(result.normalized.threads == 32);  // validate clamps 1..32
    assert(p.max_concurrent && *p.max_concurrent == 4);
    assert(p.global_speed_bytes && *p.global_speed_bytes == 512 * 1024);
    assert(p.speed_limiter_on);
    assert(in.per_job_default_speed_bytes &&
           *in.per_job_default_speed_bytes == 128 * 1024);
    assert(p.host_threads && p.host_threads->size() == 2);
    assert(p.host_threads->at("Example.COM") == 32);  // clamped, lines w/o '=' or bad numbers skipped
    assert(result.normalized.proxy_url == "http://proxy.example:8080");
    assert(result.normalized.proxy_bypass == "localhost;127.0.0.1");
    assert(p.manual_user_agent == "TestUA/1.0");
    assert(p.theme == "light" && p.progress_view == "minimized");
    assert(!p.show_file_info && p.show_completion_notification == false);
    assert(in.show_queue_panel && in.ignore_last_modified);
    assert(in.launch_on_startup && !in.remember_category && in.server_file_date);
    assert(in.allowed_extensions == "mp4 zip" && in.blocked_sites == "*.bad.example");
    assert(in.sound_completed == "C:\\snd\\done.wav");
    assert(in.site_logins.size() == 1 && in.site_logins[0].second == "alice");
    // Categories round-trip through validate_categories_json.
    assert(result.normalized.categories.size() == 1);
    assert(result.normalized.categories[0].name == "Video");
    assert(result.normalized.categories_json.find("\"Video\"") != std::string::npos);

    // Values derived back from the model keep the same facts.
    OptionsWindowValues back = options_values_from_input(in);
    assert(back.threads_text == "99");  // back-values come from the raw input model
    assert(back.global_speed_kb_text == "512");
    assert(back.download_dir == "C:\\DL");
    assert(back.host_threads_text.find("y.org=2") != std::string::npos);
}

void options_refusals() {
    OptionsWindowValues v;
    v.download_dir = "C:\\DL";
    v.temp_dir = "C:\\DL\\tmp";
    v.threads_text = "abc";  // Python: "must be numbers" refusal
    OptionsWindowInput in;
    ui_parity::OptionsResult result;
    std::string error;
    assert(!collect_and_validate_options(v, in, result, error));
    assert(error == "Connections and speed limit must be numbers.");

    v.threads_text = "8";
    v.download_dir = "   ";  // Python refuses empty folders
    assert(!collect_and_validate_options(v, in, result, error));
    assert(result.has_code(ui_parity::OptionIssueCode::empty_download_dir));

    v.download_dir = "C:\\DL";
    v.temp_dir = "";  // temp_dir_required=true by default in the dialog
    assert(!collect_and_validate_options(v, in, result, error));
    assert(result.has_code(ui_parity::OptionIssueCode::empty_temp_dir));

    v.temp_dir = "C:\\DL\\tmp";
    v.proxy_url = "http://user:pass@proxy.example:8080";  // native: no userinfo
    assert(!collect_and_validate_options(v, in, result, error));
    assert(result.has_code(ui_parity::OptionIssueCode::invalid_proxy));
    assert(!error.empty());
}

void schedule_json_exact_formats() {
    std::string out, error;
    // Disabled.
    ScheduleInput off;
    assert(build_schedule_json(off, out, error));
    assert(out == "{\"enabled\":false}");
    // Once with stop: exact native schema text.
    ScheduleInput once;
    once.enabled = true;
    once.daily = false;
    once.start_at = 1893456000;
    once.stop_at = 1893460000;
    assert(build_schedule_json(once, out, error));
    assert(out == "{\"enabled\":true,\"mode\":\"once\","
                  "\"start_at\":1893456000,\"stop_at\":1893460000}");
    double start = 0, stop = 0;
    assert(native_once_active_window(out, start, stop));
    assert(start == 1893456000 && stop == 1893460000);
    // Once without stop -> stop_at:0, which schedule_active reads as no stop.
    once.stop_at.reset();
    assert(build_schedule_json(once, out, error));
    assert(out.find("\"stop_at\":0") != std::string::npos);
    // Stop must be after start (dialogs.py:1273-1274).
    once.stop_at = once.start_at;
    assert(!build_schedule_json(once, out, error));
    assert(error == "The stop time must be after the start time.");
    // Daily: times normalized, days Monday=0..Sunday=6.
    ScheduleInput daily;
    daily.enabled = true;
    daily.daily = true;
    daily.time = "9:05";
    daily.stop_time = "17:30";
    daily.days = {true, false, true, false, false, true, false};
    assert(build_schedule_json(daily, out, error));
    assert(out == "{\"enabled\":true,\"mode\":\"daily\",\"time\":\"09:05\","
                  "\"stop_time\":\"17:30\",\"days\":[0,2,5]}");
    Json root;
    assert(JsonParser(out).parse(root));
    assert(root.string("mode") == "daily" && root.string("time") == "09:05");
    assert(root.get("days") && root.get("days")->items.size() == 3);
    // Daily with no days / bad time refused with the Python messages.
    daily.days = {false, false, false, false, false, false, false};
    assert(!build_schedule_json(daily, out, error));
    assert(error == "Select at least one day.");
    daily.days = {true, true, true, true, true, true, true};
    daily.time = "25:00";
    assert(!build_schedule_json(daily, out, error));
    assert(error == "Use HH:MM for the time.");
    // Round-trip parse of the daily text.
    ScheduleInput parsed;
    assert(parse_schedule_json(
        "{\"enabled\":true,\"mode\":\"daily\",\"time\":\"09:05\","
        "\"stop_time\":\"\",\"days\":[1,3]}", parsed));
    assert(parsed.enabled && parsed.daily && parsed.time == "09:05");
    assert(!parsed.days[0] && parsed.days[1] && !parsed.days[2] && parsed.days[3]);
}

void schedule_datetime_text() {
    std::int64_t epoch = 0;
    assert(parse_datetime_text("2026-03-15 12:30", epoch));
    // A midday local time round-trips through format in any time zone.
    assert(format_datetime_text(epoch) == "2026-03-15 12:30");
    assert(parse_datetime_text("2026-03-15T08:05", epoch));
    assert(format_datetime_text(epoch) == "2026-03-15 08:05");
    // Impossible calendar dates and junk are refused, not normalized.
    assert(!parse_datetime_text("2026-02-30 10:00", epoch));
    assert(!parse_datetime_text("2026-13-01 10:00", epoch));
    assert(!parse_datetime_text("2026-01-01 24:00", epoch));
    assert(!parse_datetime_text("tomorrow", epoch));
    assert(!parse_datetime_text("", epoch));
}

void scheduler_reorder_sections() {
    std::vector<SchedulerJobRow> rows = {
        {1, "a.mp4", "downloading", "1 MB", ""},
        {2, "b.mp4", "paused", "2 MB", ""},
        {3, "c.mp4", "paused", "3 MB", ""},
        {4, "d.mp4", "error", "4 MB", ""},
        {5, "e.mp4", "error", "5 MB", ""},
    };
    // Move paused row 3 up: swaps with 2; active row 1 and errors pinned.
    auto moved = move_jobs_in_queue(rows, {3}, -1);
    assert(moved.size() == 5);
    assert(moved[0].id == 1 && moved[1].id == 3 && moved[2].id == 2);
    assert(moved[3].id == 4 && moved[4].id == 5);
    // Active rows never move even when selected.
    moved = move_jobs_in_queue(rows, {1}, 1);
    assert(moved[1].id == 2 && moved[0].id == 1);
    // Pending selection cannot cross into the error section.
    moved = move_jobs_in_queue(rows, {3}, 1);
    assert(moved[2].id == 3 && moved[3].id == 4);
    // Error section moves internally.
    moved = move_jobs_in_queue(rows, {5}, -1);
    assert(moved[3].id == 5 && moved[4].id == 4);
    // Persist order is pending + errors (engine re-derives active).
    auto ids = reorderable_job_ids(rows);
    assert((ids == std::vector<std::int64_t>{2, 3, 4, 5}));
    // Queue data built from stored JSON derives once-mode texts.
    assert(!scheduler_queue_from_json("Default", true, 3, 0, "{}").schedule.enabled);
    auto data = scheduler_queue_from_json(
        "Default", true, 3, 0,
        "{\"enabled\":true,\"mode\":\"once\",\"start_at\":1893456000,"
        "\"stop_at\":1893460000}");
    assert(data.schedule.enabled && !data.schedule.daily);
    assert(data.schedule.start_at == 1893456000);
    assert(!data.start_at_text.empty() && data.stop_enabled);
    std::int64_t epoch = 0;
    assert(parse_datetime_text(data.start_at_text, epoch));
    assert(epoch == 1893456000);
    // Sidebar label + status text (dialogs.py:847-850, 944-947).
    assert(scheduler_queue_label("Default", 2, true) ==
           "Main (2) \xC2\xB7 Running");
    assert(scheduler_queue_label("Night", 0, false) ==
           "Night (0) \xC2\xB7 Stopped");
    assert(scheduler_status_text(data) ==
           "Running \xC2\xB7 3 files at once \xC2\xB7 Scheduled");
    assert(scheduler_queue_name_taken({data}, "default"));
    assert(!scheduler_queue_name_taken({data}, "Night"));
    // Drag-drop order: within-section moves land; cross-section/self drop.
    std::vector<SchedulerJobRow> dropped;
    assert(scheduler_drop_order(rows, {3}, 2, false, dropped));
    assert(dropped[0].id == 1 && dropped[1].id == 3 && dropped[2].id == 2);
    assert(scheduler_drop_order(rows, {2}, 3, true, dropped));
    assert(dropped[1].id == 3 && dropped[2].id == 2);
    assert(!scheduler_drop_order(rows, {3}, 4, false, dropped));
    assert(!scheduler_drop_order(rows, {2}, 2, false, dropped));
    assert(!scheduler_drop_order(rows, {1}, 2, false, dropped));
    assert(!scheduler_drop_order(rows, {2, 4}, 3, false, dropped));
    // Epoch parts round-trip; impossible dates refused.
    std::int64_t parts_epoch = 0;
    assert(scheduler_epoch_from_parts(2026, 3, 15, 8, 5, parts_epoch));
    int y = 0, mo = 0, d = 0, h = 0, mi = 0;
    scheduler_parts_from_epoch(parts_epoch, y, mo, d, h, mi);
    assert(y == 2026 && mo == 3 && d == 15 && h == 8 && mi == 5);
    assert(!scheduler_epoch_from_parts(2026, 2, 30, 8, 5, parts_epoch));
    assert(!scheduler_epoch_from_parts(1999, 1, 1, 0, 0, parts_epoch));
}

void queues_manager_rules() {
    std::vector<QueueManagerRow> rows = {
        {"Default", 3, 0, true, false, 2},
        {"Fast", 2, 1, true, false, 5},
        {"Slow", 1, 0, false, true, 0},
    };
    std::string error;
    // Default protections (dialogs.py:577,599 / state.py store guards).
    assert(queue_name_is_default("Default"));
    assert(!can_rename_queue("Default") && !can_remove_queue("Default"));
    assert(can_rename_queue("Fast") && can_remove_queue("Fast"));
    assert(!try_rename_queue(rows, "Default", "Main", error));
    assert(!error.empty());
    assert(!try_remove_queue(rows, "Default", true, error));
    assert(!error.empty());
    assert(rows.size() == 3);
    // Limits/retries on Default ARE allowed (Python applies to every row).
    assert(try_set_queue_limit(rows, "Default", 99, error));
    assert(rows[0].limit == 16);  // clamp 1..16
    assert(try_set_queue_retries(rows, "Default", 99, error));
    assert(rows[0].retries == 99);  // values above the old 0..20 cap are valid
    assert(try_set_queue_retries(rows, "Default", 18, error));
    assert(rows[0].retries == 18);
    // Duplicate names refused case-insensitively (dialogs.py:556,584).
    assert(!try_add_queue(rows, "fast", 1, 0, error));
    assert(error == "A queue with that name already exists.");
    assert(!try_add_queue(rows, "  ", 1, 0, error));
    // Add clamps, rename records, remove keeps the move-to choice.
    assert(try_add_queue(rows, "Bulk", 99, 99, error));
    assert(rows.back().limit == 16 && rows.back().retries == 99);
    assert(rows.back().limit_retries);
    assert(try_rename_queue(rows, "Slow", "Nightly", error));
    assert(find_queue(rows, "Nightly") != nullptr);
    assert(find_queue(rows, "Slow") == nullptr);
    RemovedQueue removed;
    assert(try_remove_queue(rows, "Fast", false, error, &removed));
    assert(removed.name == "Fast" && !removed.move_members_to_default);
    assert(find_queue(rows, "Fast") == nullptr);
    // State display mirrors QueueDialog._insert running/stopped.
    assert(queue_state_text(rows[0]) == "running");
    assert(queue_state_text(*find_queue(rows, "Nightly")) == "stopped scheduled");
}

void check_fit(HWND dialog, int pages) {
    assert(dialog && GetWindowTextLengthW(dialog));
    HWND tab = FindWindowExW(dialog, nullptr, WC_TABCONTROLW, nullptr);
    assert(tab && TabCtrl_GetItemCount(tab) == pages);
    RECT anchor{};
    GetWindowRect(dialog, &anchor);
    for (int dpi : {96, 120, 144, 96}) {
        SendMessageW(dialog, WM_DPICHANGED, MAKELONG(dpi, dpi),
                     reinterpret_cast<LPARAM>(&anchor));
        RECT client{};
        GetClientRect(dialog, &client);
        for (int page = 0; page < pages; ++page) {
            TabCtrl_SetCurSel(tab, page);
            NMHDR change{tab, static_cast<UINT_PTR>(GetDlgCtrlID(tab)), TCN_SELCHANGE};
            SendMessageW(dialog, WM_NOTIFY, change.idFrom, reinterpret_cast<LPARAM>(&change));
            // WS_VISIBLE indicates the current page even with a hidden parent.
            for (HWND child = GetWindow(dialog, GW_CHILD); child;
                 child = GetWindow(child, GW_HWNDNEXT)) {
                if (!(GetWindowLongW(child, GWL_STYLE) & WS_VISIBLE)) continue;
                RECT r{};
                GetWindowRect(child, &r);
                MapWindowPoints(nullptr, dialog, reinterpret_cast<POINT*>(&r), 2);
                assert(r.left >= 6 && r.top >= 6 && r.right <= client.right - 6 &&
                       r.bottom <= client.bottom - 6);
            }
        }
    }
}

void dialog_layout_and_selection() {
    using namespace ui_windows::detail;
    init_common_controls();
    assert(ensure_options_class() && ensure_scheduler_class());
    OptionsState options;
    HWND window = create_dialog(nullptr, L"MyDMNativeOptionsDialog", L"Options",
                                options_client, &options);
    check_fit(window, 8);
    DestroyWindow(window);

    SchedulerState scheduler;
    SchedulerQueueData queue;
    queue.name = "Default";
    queue.jobs = {{1, "a", "paused", "", ""}, {2, "b", "paused", "", ""},
                  {3, "c", "paused", "", ""}};
    scheduler.input.queues = {queue};
    scheduler.input.refresh_queues = [&] { return std::vector<SchedulerQueueData>{queue}; };
    window = create_dialog(nullptr, L"MyDMNativeSchedulerDialog", L"Scheduler",
                           scheduler_client, &scheduler);
    check_fit(window, 2);
    HWND list = scheduler.jobs_list;
    assert(ListView_GetSelectedCount(list) == 0);
    assert(ListView_GetExtendedListViewStyle(list) & LVS_EX_FULLROWSELECT);
    // Reproduce a themed control reporting CDIS_SELECTED on an idle row.
    auto background = [&](int row) {
        NMLVCUSTOMDRAW draw{};
        draw.nmcd.hdr.hwndFrom = list;
        draw.nmcd.hdr.code = NM_CUSTOMDRAW;
        draw.nmcd.dwDrawStage = CDDS_ITEMPREPAINT;
        draw.nmcd.dwItemSpec = row;
        draw.nmcd.uItemState = CDIS_SELECTED;
        SendMessageW(window, WM_NOTIFY, kSchJobs, reinterpret_cast<LPARAM>(&draw));
        return draw.clrTextBk;
    };
    for (bool dark : {true, false}) {
        native_theme_controls::apply(window, dark);
        auto colors = native_theme_controls::palette(dark);
        assert(background(0) == colors.row);
        ListView_SetItemState(list, 1, LVIS_SELECTED, LVIS_SELECTED);
        ListView_SetItemState(list, 2, LVIS_SELECTED, LVIS_SELECTED);
        assert(ListView_GetSelectedCount(list) == 2);
        assert(background(1) == colors.selected && background(0) == colors.row);
    }
    SetWindowTextW(scheduler.limit_edit, L"7");
    std::swap(queue.jobs[0], queue.jobs[2]);
    queue.jobs[1].status = "downloading";
    SendMessageW(window, WM_TIMER, kSchRefreshTimer, 0);
    assert(edit_text(scheduler.limit_edit) == "7" && scheduler.dirty);
    assert(scheduler.jobs[1].status == "downloading");
    assert(scheduler_selected_ids(&scheduler) == std::vector<std::int64_t>({3, 2}));
    DestroyWindow(window);
}

int main(int argc, char** argv) {
    assert(options_fn && scheduler_fn && queues_fn);
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "tab_names") tab_names_exact();
    else if (name == "options_collect") options_round_trip_and_collect();
    else if (name == "options_refusals") options_refusals();
    else if (name == "schedule_json") schedule_json_exact_formats();
    else if (name == "schedule_datetime") schedule_datetime_text();
    else if (name == "scheduler_reorder") scheduler_reorder_sections();
    else if (name == "queues_manager") queues_manager_rules();
    else if (name == "dialog_layout") dialog_layout_and_selection();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUiWindowsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-ui-windows-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "windows.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "windows.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe),
             "-lcomctl32", "-lgdi32", "-lcomdlg32", "-lshell32"],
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

    def test_options_tab_names_exact_python_order(self):
        self.check("tab_names")

    def test_options_collect_and_validate_mapping(self):
        self.check("options_collect")

    def test_options_refuses_invalid_like_python_ok(self):
        self.check("options_refusals")

    def test_schedule_json_exact_native_schema(self):
        self.check("schedule_json")

    def test_schedule_datetime_text_validation(self):
        self.check("schedule_datetime")

    def test_scheduler_reorder_respects_sections(self):
        self.check("scheduler_reorder")

    def test_queues_manager_default_protections(self):
        self.check("queues_manager")

    def test_tab_bounds_selection_and_refresh(self):
        self.check("dialog_layout")

    def test_header_structure_no_store_no_credentials(self):
        text = (ROOT / "native" / "ui_windows.h").read_text(encoding="utf-8")
        low = text.lower()
        # Custom modal windows following the ui_dialogs.h pattern.
        for needle in ("mydmnativeoptionsdialog", "mydmnativeschedulerdialog",
                       "mydmnativequeuesdialog", "postquitmessage",
                       "enablewindow(parent, false)", "enablewindow(parent, true)",
                       "wm_close", "isdialogmessagew", "registerclassw",
                       "wc_tabcontrolw", "wc_listvieww", "initcommoncontrolsex"):
            self.assertIn(needle, low)
        for banned in ("messageboxw(", "sqlite3", "store::", "winhttp"):
            self.assertNotIn(banned, low)
        # Exact Python tab names and key Python control labels.
        for label in ("General", "File Types", "Connection", "Save To",
                      "Downloads", "HTTP Proxy", "Site Logins", "Sounds",
                      "One-time downloading", "Periodic synchronization",
                      "Daily / selected days",
                      "Start download on MyDM startup", "Start download at",
                      "Stop download at",
                      "Number of retries for each file if downloading failed :",
                      "Remove from queue", "Download",
                      "files at the same time", "File Name", "Time left",
                      "Start now", "Stop", "Help",
                      "Remember the last folder used for each category"):
            self.assertIn(label, text)
        for weekday in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
                        "Saturday", "Sunday"):
            self.assertIn('L"' + weekday + '"', text)
        # No credential entry field exists anywhere in the header.
        self.assertNotIn("Password:", text)
        self.assertNotIn("password_edit", low)
        self.assertNotIn("std::string cookie", low)


if __name__ == "__main__":
    unittest.main()
