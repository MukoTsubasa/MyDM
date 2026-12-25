"""Compile-only tests for native/ui_dialogs2.h Win32 dialog implementations.

Compiles a TU including ui_dialogs2.h with zig c++ -std=c++17/-Werror and
asserts every show_* entry point exists by taking its exact function
pointer. No real windows are opened: show_* functions are never called,
only the pure helpers are exercised (batch '#' expansion with live
Python's no-padding rule app/dialogs.py:467, File Properties collect
app/main.py:556-656, progress presenter app/main.py:770-1013 +
app/progress.py, columns/toolbar/category/drop-target helpers,
export/import formats app/main.py:3438-3497, exact help texts
app/main.py:3832-3865/3939-3952, and the font size rule
app/dialogs.py:1517-1550).
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "ui_dialogs2.h"
#include <cassert>
#include <cmath>
#include <iostream>
#include <string>
#include <type_traits>

using namespace ui_dialogs2;

// Entry-point signatures (function pointers; dialogs are never opened).
using BatchFn = BatchDialogResult (*)(HWND, const BatchDialogInput&);
using FilePropsFn = FilePropertiesResult (*)(HWND, const FilePropertiesInput&);
using ProgressShowFn = bool (*)(HWND, ProgressWindow&, const ProgressDialogInput&);
using ProgressRefreshFn = bool (*)(ProgressWindow&, const ProgressSnapshot&);
using ProgressCloseFn = void (*)(ProgressWindow&);
using ColumnsFn = ColumnsDialogResult (*)(HWND, const ColumnsDialogInput&);
using ToolbarFn = ToolbarDialogResult (*)(HWND, const ToolbarDialogInput&);
using CategoryFn = CategoryDialogResult (*)(HWND, const CategoryDialogInput&);
using DropFn = bool (*)(HWND, DropTargetWindow&, const DropTargetInput&);
using HelpIdFn = bool (*)(HWND, HelpTopicId);
using HelpTopicFn = bool (*)(HWND, const HelpTopic&);
using FontFn = FontChoiceResult (*)(HWND, const FontChoiceInput&);
BatchFn const batch_fn = static_cast<BatchFn>(&show_batch_dialog);
FilePropsFn const file_props_fn =
    static_cast<FilePropsFn>(&show_file_properties_dialog);
ProgressShowFn const progress_show_fn =
    static_cast<ProgressShowFn>(&show_progress_dialog);
ProgressRefreshFn const progress_refresh_fn =
    static_cast<ProgressRefreshFn>(&refresh_progress_window);
ProgressCloseFn const progress_close_fn =
    static_cast<ProgressCloseFn>(&close_progress_window);
ColumnsFn const columns_fn = static_cast<ColumnsFn>(&show_columns_dialog);
ToolbarFn const toolbar_fn = static_cast<ToolbarFn>(&show_toolbar_dialog);
CategoryFn const category_fn = static_cast<CategoryFn>(&show_category_dialog);
DropFn const drop_fn = static_cast<DropFn>(&show_drop_target);
HelpIdFn const help_id_fn = static_cast<HelpIdFn>(&show_help_topic);
HelpTopicFn const help_topic_fn = static_cast<HelpTopicFn>(&show_help_topic);
FontFn const font_fn = static_cast<FontFn>(&show_font_dialog);

void batch_pattern_expansion() {
    std::vector<std::string> out;
    std::string error;
    // Live Python (dialogs.py:467): "{#}" then "#" replaced by str(i);
    // there is NO zero-padding, and every marker is replaced.
    assert(expand_numbered_pattern("https://x.test/f{#}.mp4", 1, 3, out, error));
    assert((out == std::vector<std::string>{"https://x.test/f1.mp4",
                                             "https://x.test/f2.mp4",
                                             "https://x.test/f3.mp4"}));
    assert(expand_numbered_pattern("https://x.test/f#1-5#.ext", 1, 2, out, error));
    assert((out == std::vector<std::string>{"https://x.test/f11-51.ext",
                                             "https://x.test/f21-52.ext"}));
    // No marker in the pattern: the same URL repeats (Python semantics).
    assert(expand_numbered_pattern("https://x.test/a.mp4", 1, 2, out, error));
    assert(out.size() == 2 && out[0] == out[1]);
    // Range rules (dialogs.py:463): last<first or span > 10000 refused.
    assert(!expand_numbered_pattern("https://x/f#", 5, 4, out, error));
    assert(error == "Use a range of at most 10,000 URLs.");
    assert(!expand_numbered_pattern("https://x/f#", 1, 10002, out, error));
    assert(error == "Use a range of at most 10,000 URLs.");
    assert(expand_numbered_pattern("https://x/f#", 1, 10001, out, error));
    assert(out.size() == 10001 && out.front() == "https://x/f1" &&
           out.back() == "https://x/f10001");
}

void batch_parse_and_collect() {
    // List path: stripped lines, lowercase http(s) literals only.
    auto urls = parse_url_lines(
        "  https://a.test/1.mp4 \nftp://skip.test/x\nHTTP://upper.test/y\n"
        "\nhttps://b.test/2.mp4\n");
    assert((urls == std::vector<std::string>{"https://a.test/1.mp4",
                                              "https://b.test/2.mp4"}));
    // Pattern wins over the list; numbers must parse (dialogs.py:456-474).
    BatchValues v;
    v.urls_text = "https://list.test/a.mp4\n";
    v.pattern = " https://x.test/f{#}.mp4 ";
    v.first_text = " 9 ";
    v.last_text = "10";
    v.category = "Video";
    v.queue = "Fast";
    v.start_now = true;
    BatchDialogResult r;
    assert(collect_batch(v, r));
    assert(r.accepted && r.start_now && r.category == "Video" &&
           r.queue == "Fast");
    assert((r.urls == std::vector<std::string>{"https://x.test/f9.mp4",
                                               "https://x.test/f10.mp4"}));
    v.pattern = "https://x.test/f#";
    v.first_text = "one";
    assert(!collect_batch(v, r));
    assert(r.error == "Pattern range must be numbers." && !r.accepted);
    v.pattern = "";
    v.urls_text = "not a url\n";
    assert(!collect_batch(v, r));
    assert(r.error == "Enter at least one HTTP(S) URL.");
    // Category combobox order is dialogs.py:440-441 verbatim.
    const auto& cats = batch_category_choices();
    assert(cats.size() == 7 && std::string(cats[0]) == "General" &&
           std::string(cats[3]) == "Compressed" &&
           std::string(cats[6]) == "Images");
    // Defaults: From 1 / To 10, General / Default, add paused.
    BatchValues d;
    assert(d.first_text == "1" && d.last_text == "10" && !d.start_now);
}

void file_properties_helpers() {
    // Type: last-dot extension, splitext semantics (main.py:585-586).
    assert(file_type_display("movie.mp4") == "MP4 File");
    assert(file_type_display("archive.tar.gz") == "GZ File");
    assert(file_type_display("README") == "File");
    assert(file_type_display(".hidden") == "File");
    // Status capitalize + Size lines (main.py:587-589).
    assert(capitalize_ascii("downloading") == "Downloading");
    assert(capitalize_ascii("PAUSED") == "Paused");
    assert(file_size_display(0) == "Unknown");
    assert(file_size_display(2048) == "2.00 KB (2,048 bytes)");
    assert(file_size_display(1234567).find("(1,234,567 bytes)") !=
           std::string::npos);
    // Save To fallback, Move/Open enablement (main.py:594,598-599,630).
    FilePropertiesInput in;
    in.filename = "a.mp4";
    in.dest_dir = "C:\\DL";
    assert(file_save_to_path(in) == "C:\\DL\\a.mp4");
    in.final_path = "D:\\Movies\\b.mp4";
    assert(file_save_to_path(in) == "D:\\Movies\\b.mp4");
    for (const char* s : {"queued", "paused", "error", "canceled", "completed"})
        assert(file_move_enabled(s));
    assert(!file_move_enabled("downloading") && !file_move_enabled("probing"));
    assert(file_open_enabled("completed") && !file_open_enabled("paused"));
    // Referer: first case-insensitive "referer" header (main.py:622-624).
    in.headers = {{"Accept", "*/*"}, {"REFERER", "https://page.test/"}};
    assert(referer_from_headers(in.headers) == "https://page.test/");
    assert(source_display_text("") == "Not recorded");
    assert(source_is_link("https://page.test/") &&
           !source_is_link("www.page.test"));
    // _save strips and reports a change only vs the stored text.
    in.description = "old note";
    auto saved = collect_file_properties(in, "  new note ");
    assert(saved.saved && saved.description == "new note" &&
           saved.description_changed);
    auto same = collect_file_properties(in, "old note  ");
    assert(same.saved && !same.description_changed);
    auto opened = collect_file_properties(in, "old note", true);
    assert(opened.saved && opened.open_requested);

    // Phase 2 bottom rows: Last try, Result, Details only for errors.
    FilePropertiesInput p;
    p.status = "completed";
    auto v = file_properties_status(p);
    assert(v.last_try == "Not tried yet");
    assert(v.result == "Completed");
    assert(!v.show_details && v.details.empty());
    assert(file_properties_dialog_height(p) == 428);
    p.last_attempt_at = 1700000000.0;
    assert(file_properties_last_try(p.last_attempt_at) != "Not tried yet");
    assert(file_properties_last_try(0.0) == "Not tried yet");

    p.status = "downloading";
    assert(file_properties_status(p).result == "Downloading");

    p.status = "paused";
    p.pause_reason = "";
    assert(file_properties_status(p).result == "Paused by user");
    p.pause_reason = "user";
    assert(file_properties_status(p).result == "Paused by user");
    p.pause_reason = "queue";
    assert(file_properties_status(p).result == "Stopped with queue");
    p.pause_reason = "interrupted";
    assert(file_properties_status(p).result == "Interrupted when app closed");

    p.status = "canceled";
    assert(file_properties_status(p).result == "Cancelled by user");
    p.status = "queued";
    p.retry_count = 0;
    assert(file_properties_status(p).result == "Waiting in queue");
    p.status = "queued";
    p.retry_count = 2;
    p.next_retry_at = 1700000030.0;
    p.limit_retries = true;
    p.max_retries = 10;
    assert(file_properties_status(p).result ==
           "Failed and waiting to retry (2 of 10)");
    p.limit_retries = false;
    p.max_retries = 10;
    assert(file_properties_status(p).result ==
           "Failed and waiting to retry (2)");

    // Needs refresh / resume not supported / exhausted retries / Failed.
    p = FilePropertiesInput{};
    p.status = "error";
    p.error_code = "NEEDS_REFRESH";
    p.error_message = "HTTP 410";
    auto needs = file_properties_status(p);
    assert(needs.result == "Needs refresh");
    assert(needs.show_details && needs.details == "HTTP 410 Gone");
    assert(file_properties_dialog_height(p) == 460);
    p.error_message = "HTTP 403 (gone)";
    assert(file_properties_error_detail(p.error_code, p.error_message) ==
           "HTTP 403 Forbidden (gone)");
    p.error_code = "RESUME_UNSUPPORTED";
    p.error_message = "";
    auto resume = file_properties_status(p);
    assert(resume.result == "Resume not supported" && resume.show_details);
    assert(!resume.details.empty());
    p.error_code = "HTTP_RETRYABLE";
    p.error_message = "HTTP 503";
    p.limit_retries = true;
    p.max_retries = 3;
    p.retry_count = 3;
    auto exhausted = file_properties_status(p);
    assert(exhausted.result == "Retries used up");
    assert(exhausted.details == "HTTP 503 Service Unavailable");
    p.retry_count = 0;
    assert(file_properties_status(p).result == "Failed");
    // AUTH_REQUIRED shares the Needs refresh result but keeps its details.
    p.error_code = "AUTH_REQUIRED";
    p.error_message = "HTTP 401";
    assert(file_properties_status(p).result == "Needs refresh");
    assert(file_properties_status(p).details == "HTTP 401 Unauthorized");
}

ProgressSnapshot sample_snapshot(const std::string& status) {
    ProgressSnapshot d;
    d.url = "https://cdn.test/movie.mp4";
    d.filename = "movie.mp4";
    d.status = status;
    d.size = 2048;
    d.downloaded = 1024;
    d.progress = 0.5;
    d.speed = 2048;
    d.eta = 187;
    d.threads = 2;
    d.ranges = true;
    d.segments = {{0, 0, 100, "active"}, {1, 100, 300, "done"}};
    return d;
}

void progress_view_download() {
    ProgressPresenter presenter;
    auto v = build_progress_view(presenter, sample_snapshot("downloading"));
    assert(v.title == "50.00% movie.mp4");  // main.py:919
    assert(v.url == "https://cdn.test/movie.mp4");
    assert(v.status_text == "Receiving data... (50.00%)");
    assert(v.size_text == "2.00 KB");
    assert(v.downloaded_text == "1.00 KB  (50.00%)");
    assert(v.rate_text == "2.00 KB/s");
    assert(v.eta_text == "3 min 7 sec");
    assert(v.resume_text == "Yes");
    assert(v.pct_value == 50.0);
    assert(v.pause_button_text == "Pause" && v.pause_enabled);
    assert(v.threads_label ==
           "Start positions and download progress by connections  (2 threads)");
    assert(!v.finished && v.changed);
    // A repeated identical tick is signature-deduped (flicker rule).
    auto again = build_progress_view(presenter, sample_snapshot("downloading"));
    assert(!again.changed);
}

void progress_view_held_and_segments() {
    ProgressPresenter presenter;
    (void)build_progress_view(presenter, sample_snapshot("downloading"));
    // Stalled paused tick: held rate/ETA shown, status is the bare pct,
    // slots report Disconnected, and the button flips to Start.
    auto stalled = sample_snapshot("paused");
    stalled.speed = 0;
    stalled.eta = 0;
    auto v = build_progress_view(presenter, stalled);
    assert(v.status_text == "50.00%");
    assert(v.rate_text == "2.00 KB/s");     // held (main.py:935-938)
    assert(v.eta_text == "3 min 7 sec");    // held (main.py:944-945)
    assert(v.pause_button_text == "Start" && v.pause_enabled);
    assert(v.slot_rows.size() == 2);
    assert(v.slot_rows[0].info == "Disconnected");
    // Slot amounts: active bytes, and done bytes over its start offset.
    assert(v.slot_rows[0].amount == 100 && v.slot_rows[1].amount == 200);
    // Segment spans for a 100px bar over 300 bytes total (progress.py).
    auto spans = segment_spans_for(stalled.segments, 300, 100);
    assert(spans.size() == 2);
    assert(spans[0].x0 == 0 && spans[0].x1 == 33 && spans[0].status == "active");
    assert(spans[1].x0 == 33 && spans[1].x1 == 100 && spans[1].status == "done");
    assert(segment_spans_for(stalled.segments, 0, 100).empty());
    // Completed tick clears ETA and marks finished (main.py:947,962).
    auto done = sample_snapshot("completed");
    done.speed = 0;
    auto fin = build_progress_view(presenter, done);
    assert(fin.status_text == "Complete" && fin.eta_text.empty() &&
           fin.finished);
    assert(fin.rate_text == "\xE2\x80\x94");  // speed 0, non-stalled status
    // Queue label + unknown-size em dash + no-resume.
    ProgressPresenter fresh;
    auto q = sample_snapshot("queued");
    q.size = 0;
    q.ranges = false;
    q.speed = 0;
    auto qv = build_progress_view(fresh, q);
    assert(qv.status_text == "Queued..." && qv.size_text == "\xE2\x80\x94" &&
           qv.resume_text == "No");
    // Tab messages and details sizes are the exact Python strings.
    assert(progress_tab_message("Speed Limiter") ==
           "Use the Speed limit field in Add URL / Settings.");
    assert(progress_tab_message("Options on completion") ==
           "No post-download action is configured.");
    assert(progress_tab_message("Download status").empty());
    assert(progress_window_size(true) == std::make_pair(720, 520));
    assert(progress_window_size(false) == std::make_pair(540, 300));
    ProgressPresenter toggler;
    assert(toggler.details && !toggler.toggle_details() && toggler.toggle_details());
}

void columns_helpers() {
    auto entries = default_column_entries();
    assert(entries.size() == 7);
    assert(entries[0].name == "name" && entries[0].heading == "File Name" &&
           entries[0].width == 210);
    assert(entries[6].name == "desc" && entries[6].width == 180);
    // Label: " ✓  <heading padded to 18> <width>px" (dialogs.py:1405).
    ColumnEntry size = entries[1];
    std::string shown = column_label(size);
    assert(shown.rfind(" \xE2\x9C\x93  Size", 0) == 0);
    assert(shown.size() == 29);  // 1 + 3 + 2 + 18 + 1 + 2 ("65") + 2 ("px")
    assert(shown.substr(shown.size() - 5) == " 65px" ||
           shown.substr(shown.size() - 5) == "65px " ||
           shown.find("65px") != std::string::npos);
    size.visible = false;
    assert(column_label(size).rfind("    Size", 0) == 0);
    // Toggle / move / width (dialogs.py:1416-1444).
    assert(toggle_column_entry(entries, 1) && !entries[1].visible);
    assert(!toggle_column_entry(entries, 99));
    assert(move_column_entry(entries, 2, -1) == 1 &&
           entries[1].name == "status" && entries[2].name == "size");
    assert(move_column_entry(entries, 0, -1) == -1);  // pinned at top
    assert(set_column_width(entries, 1, "10"));       // clamps to min 35
    assert(entries[1].width == 35);
    assert(!set_column_width(entries, 1, "abc"));     // silent no-op
    assert(entries[1].width == 35);
    assert(set_column_width(entries, 1, "140") && entries[1].width == 140);
    // Collect: visible in entry order, full order kept, widths map.
    auto r = collect_columns(entries);
    assert(r.accepted && r.full_order.size() == 7 && r.visible_order.size() == 6);
    assert(r.widths.at("status") == 140 && r.entries[1].name == "status");
    // make_column_entries defaults width 100, heading falls back to name.
    auto made = make_column_entries({"size", "bogus"}, {{"size", "Size"}},
                                    {{"size", 65}}, {"bogus"});
    assert(made[0].visible == false && made[0].heading == "Size");
    assert(made[1].visible && made[1].heading == "bogus" &&
           made[1].width == 100);
}

void toolbar_helpers() {
    // Size choices are the View > Toolbar menu factors (main.py:1914-1916).
    const auto& choices = toolbar_size_choices();
    assert(choices.size() == 3);
    assert(std::string(choices[0].label) == "Large Buttons" &&
           std::fabs(choices[0].scale - 1.15) < 1e-9);
    assert(std::string(choices[1].label) == "Small Buttons" &&
           std::fabs(choices[1].scale - 0.85) < 1e-9);
    assert(std::string(choices[2].label) == "Default size" &&
           std::fabs(choices[2].scale - 1.0) < 1e-9);
    assert(toolbar_scale_for_choice("Large Buttons") == 1.15);
    assert(toolbar_scale_for_choice("nonsense") == 1.0);
    assert(toolbar_size_choice_index(0.85) == 1);
    assert(toolbar_size_choice_index(7.5) == 2);
    // _toolbar_layout (main.py:1640-1649): unknown labels dropped,
    // missing ones appended, empty visible falls back to full order.
    auto layout = toolbar_layout_from_config(
        {"Add URL", "Resume", "Stop"}, {"Stop", "Bogus"}, {"Resume"});
    assert((layout.order ==
            std::vector<std::string>{"Stop", "Add URL", "Resume"}));
    assert((layout.visible == std::vector<std::string>{"Resume"}));
    auto layout2 = toolbar_layout_from_config({"Add URL", "Resume"}, {}, {});
    assert(layout2.visible == layout2.order && layout2.order.size() == 2);
    // Entries/toggle/move/collect mirror ToolbarDialog (1455-1514).
    auto entries = make_toolbar_entries(layout.order, layout.visible);
    assert(entries.size() == 3 && !entries[0].visible && entries[2].visible);
    auto all_shown = make_toolbar_entries(layout.order, {});
    assert(all_shown[0].visible);  // visible-or-labels rule (dialogs.py:1461)
    assert(toolbar_entry_label(entries[2]).rfind(" \xE2\x9C\x93  Resume", 0) == 0);
    assert(move_toolbar_entry(entries, 2, -1) == 1 &&
           entries[1].label == "Resume");
    assert(move_toolbar_entry(entries, 0, -1) == -1);
    assert(toggle_toolbar_entry(entries, 0) && entries[0].visible);
    auto r = collect_toolbar(entries, 1.15);
    assert(r.accepted && r.toolbar_scale == 1.15);
    assert((r.full_order ==
            std::vector<std::string>{"Stop", "Resume", "Add URL"}));
    assert(r.shown.size() == 2 && r.shown[0] == "Stop" &&
           r.shown[1] == "Resume");
}

void category_helpers() {
    // _ok strips; empty name is silently unstorable (main.py:3716-3717).
    CategoryDialogResult r;
    assert(collect_category({"  Video ", " mp4 mkv ", " Video "}, r));
    assert(r.accepted && r.name == "Video" && r.extensions == "mp4 mkv" &&
           r.folder == "Video" && r.error.empty());
    assert(!collect_category({"   ", "mp4", "Video"}, r));
    assert(!r.accepted && r.name.empty() && r.error.empty());  // no message
    // manage_categories input derivation (main.py:3708-3712).
    std::map<std::string, std::pair<std::string, std::string>> custom = {
        {"Music", {"mp3 ogg", "Tunes"}}};
    auto missing = category_input_for("Video", custom);
    assert(missing.extensions.empty() && missing.folder == "Video");
    auto existing = category_input_for("Music", custom);
    assert(existing.extensions == "mp3 ogg" && existing.folder == "Tunes");
    const auto& names = default_category_names();
    assert(names.size() == 5 && std::string(names[0]) == "Compressed" &&
           std::string(names[4]) == "Video");
    assert(category_pick_prompt({"Video", "Music"}) ==
           "Edit which category? Current: Video, Music");
}

void drop_target_helpers() {
    DropTargetModel model;
    assert(!model.open && !model.visible);
    drop_target_open_model(model);
    assert(model.open && model.visible);
    drop_target_hide_model(model);
    assert(model.open && !model.visible);
    // Add downloads: http(s) lines only (dialogs.py:1823-1826).
    auto urls = drop_target_submit_model(
        model, " https://a.test/1.mp4 \nftp://skip.test/x\nhttps://b.test/2.mp4\n");
    assert(urls.size() == 2 && model.submitted && !model.open);
    assert(model.submitted_urls[1] == "https://b.test/2.mp4");
    // Closing without Add collects nothing (main.py:3527-3531).
    drop_target_open_model(model, "https://c.test/3.mp4");
    drop_target_discard_model(model);
    assert(!model.open && model.submitted_urls.empty() && model.text.size() > 0);
}

void export_import_round_trip() {
    std::vector<ExportJob> jobs = {
        {"https://x.test/a.mp4", "a.mp4", "C:\\DL\\Video", "Video", "note", "", "Default"},
        {"https://x.test/b.zip", "b.zip", "", "Compressed", "", "https://p.test/", "Fast"},
    };
    // Text format: url<TAB>filename<TAB>category<TAB>description lines.
    std::string text = export_jobs_text(jobs);
    assert(text ==
           "https://x.test/a.mp4\ta.mp4\tVideo\tnote\n"
           "https://x.test/b.zip\tb.zip\tCompressed\t\n");
    auto from_text = import_jobs_text(text);
    assert(from_text.entries.size() == 2 && from_text.skipped == 0 &&
           from_text.error.empty());
    assert(from_text.entries[0].url == jobs[0].url);
    // Python text import reads ONLY the url field (main.py:3471).
    assert(from_text.entries[0].filename.empty());
    // JSON format: python json.dump(indent=2) key order/shape.
    std::string json = export_jobs_json(jobs);
    std::string want =
        "[\n"
        "  {\n"
        "    \"url\": \"https://x.test/a.mp4\",\n"
        "    \"filename\": \"a.mp4\",\n"
        "    \"dest_dir\": \"C:\\\\DL\\\\Video\",\n"
        "    \"category\": \"Video\",\n"
        "    \"description\": \"note\",\n"
        "    \"source_url\": \"\",\n"
        "    \"queue\": \"Default\"\n"
        "  },\n"
        "  {\n"
        "    \"url\": \"https://x.test/b.zip\",\n"
        "    \"filename\": \"b.zip\",\n"
        "    \"dest_dir\": \"\",\n"
        "    \"category\": \"Compressed\",\n"
        "    \"description\": \"\",\n"
        "    \"source_url\": \"https://p.test/\",\n"
        "    \"queue\": \"Fast\"\n"
        "  }\n"
        "]";
    assert(json == want);
    assert(export_jobs_json({}) == "[]");
    // Round-trip through the tolerant importer keeps every field.
    auto from_json = import_jobs_json(json);
    assert(from_json.entries.size() == 2 && from_json.skipped == 0 &&
           from_json.error.empty());
    assert(from_json.entries[0].dest_dir == "C:\\DL\\Video" &&
           from_json.entries[1].source_url == "https://p.test/" &&
           from_json.entries[1].queue == "Fast");
    // Resolution defaults (main.py:3484-3495).
    auto resolved = resolve_import_entry(from_text.entries[0]);
    assert(resolved.filename == "a.mp4");  // filename_from_url fallback
    assert(resolved.category == "General" && resolved.queue == "Default");
    auto resolved2 = resolve_import_entry(from_json.entries[1]);
    assert(resolved2.filename == "b.zip" && resolved2.category == "Compressed");
    assert(import_status_text(2) == "Imported 2 download(s)");
}

void export_import_tolerant() {
    // Bad lines are skipped and counted; blank lines are not counted.
    auto text = import_jobs_text(
        "https://ok.test/a.mp4\tignored\n\nftp://bad.test/x\nnot-a-url\n"
        "  https://ok2.test/b.zip  \n");
    assert(text.entries.size() == 2 && text.skipped == 2 && text.total == 4);
    // Bad JSON items are skipped and counted, good ones kept.
    auto json = import_jobs_json(
        "[{\"url\":\"https://ok.test/a.mp4\",\"category\":\"Video\"},"
        "\"junk\",{\"url\":\"ftp://bad.test/x\"},"
        "{\"url\":42},{\"filename\":\"no-url.mp4\"}]");
    assert(json.entries.size() == 1 && json.skipped == 4 && json.total == 5);
    assert(json.entries[0].category_present &&
           json.entries[0].category == "Video");
    assert(json.error.empty());
    // A non-array / malformed document fails whole (ValueError path).
    auto bad = import_jobs_json("{\"url\":\"https://x.test/\"}");
    assert(bad.entries.empty() && !bad.error.empty());
    auto malformed = import_jobs_json("[{\"url\":]");
    assert(malformed.entries.empty() && !malformed.error.empty());
}

void help_topics_exact() {
    auto contents = help_topic(HelpTopicId::help_contents);
    assert(contents.title == "MyDM Help");
    assert(contents.body ==
           "Add URLs with Tasks \xE2\x86\x92 Add new download, or let the browser\n"
           "extension capture links. Double-click a row for properties.\n"
           "Full documentation: README.md in the MyDM folder.");
    // Tutorials is an alias of Help contents (main.py:3839-3840).
    auto tutorials = help_topic(HelpTopicId::tutorials);
    assert(tutorials.title == contents.title && tutorials.body == contents.body);
    auto scheduler = help_topic(HelpTopicId::scheduler_queues);
    assert(scheduler.title == "Scheduler and queues");
    assert(scheduler.body ==
           "Scheduler sets a start time for the selected download.\n"
           "Queues can be created and limited in Downloads \xE2\x86\x92 Options.");
    auto grabber = help_topic(HelpTopicId::grabber_help);
    assert(grabber.title == "Site grabber");
    assert(grabber.body ==
           "Enter a page URL and scan for downloadable links, then\n"
           "select the ones to add. Scans are limited to one page.");
    auto tip = help_topic(HelpTopicId::tip_of_day);
    assert(tip.title == "Tip of the Day");
    assert(tip.body ==
           "Right-click column headings to resize columns; the list\n"
           "scrolls horizontally when they no longer fit.");
    auto home = help_topic(HelpTopicId::home_page);
    assert(home.title == "MyDM");
    assert(home.body == "MyDM is a local project; see README.md for details.");
    // Contact Support aliases Home Page (main.py:3864-3865).
    auto contact = help_topic(HelpTopicId::contact_support);
    assert(contact.title == home.title && contact.body == home.body);
    auto friend_topic = help_topic(HelpTopicId::tell_a_friend);
    assert(friend_topic.title == "Tell a Friend");
    assert(friend_topic.body ==
           "MyDM \xE2\x80\x94 an IDM-style download manager with segmented "
           "downloads and browser capture.");
    // About is built from caller facts (main.py:3944-3952).
    auto about = make_about_topic("1.0.2", "beta", "offline", "C:\\DL");
    assert(about.title == "MyDM");
    assert(about.body ==
           "MyDM\n\nIDM-style segmented downloader with browser capture, "
           "streaming-video detection and automatic expired-link refresh.\n\n"
           "Version: 1.0.2 (beta)\nIPC: offline\nDownloads: C:\\DL");
    // Menu order (main.py:1929-1940).
    const auto& order = help_topic_order();
    assert(order.size() == 9 && order[0] == HelpTopicId::help_contents &&
           order[8] == HelpTopicId::tell_a_friend);
}

void font_helpers() {
    FontChoiceResult r;
    assert(collect_font({"Tahoma", "8"}, r));
    assert(r.accepted && r.family == "Tahoma" && r.size == 8 && r.error.empty());
    assert(collect_font({"Consolas", "6"}, r) && r.size == 6);
    assert(collect_font({"Consolas", "32"}, r) && r.size == 32);
    for (const char* bad : {"5", "33", "abc", "", "8.5"}) {
        assert(!collect_font({"Tahoma", bad}, r));
        assert(r.error == "Enter a size between 6 and 32.");
    }
    // Python caller defaults (main.py:3750-3751).
    auto normalized = normalized_font_input({"", 99});
    assert(normalized.family == "Tahoma" && normalized.size == 8);
    FontChoiceInput defaults;
    assert(defaults.family == "Tahoma" && defaults.size == 8);
    // LOGFONT conversions round-trip at 96 dpi.
    assert(font_point_to_logfont_height(8, 96) == -11);
    assert(logfont_height_to_point(-11, 96) == 8);
    assert(logfont_height_to_point(font_point_to_logfont_height(12, 96), 96) == 12);
}

int main(int argc, char** argv) {
    assert(batch_fn && file_props_fn && progress_show_fn &&
           progress_refresh_fn && progress_close_fn && columns_fn &&
           toolbar_fn && category_fn && drop_fn && help_id_fn &&
           help_topic_fn && font_fn);
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "batch_pattern") batch_pattern_expansion();
    else if (name == "batch_parse") batch_parse_and_collect();
    else if (name == "file_properties") file_properties_helpers();
    else if (name == "progress_view") progress_view_download();
    else if (name == "progress_segments") progress_view_held_and_segments();
    else if (name == "columns") columns_helpers();
    else if (name == "toolbar") toolbar_helpers();
    else if (name == "category") category_helpers();
    else if (name == "drop_target") drop_target_helpers();
    else if (name == "export_import") export_import_round_trip();
    else if (name == "import_tolerant") export_import_tolerant();
    else if (name == "help_topics") help_topics_exact();
    else if (name == "font") font_helpers();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUiDialogs2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-ui-dialogs2-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "dialogs2.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "dialogs2.exe"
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
            [str(self.exe), scenario], capture_output=True,
            text=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_batch_pattern_expansion_live_python_rule(self):
        self.check("batch_pattern")

    def test_batch_parse_and_collect(self):
        self.check("batch_parse")

    def test_file_properties_helpers(self):
        self.check("file_properties")

    def test_progress_view_downloading_tick(self):
        self.check("progress_view")

    def test_progress_held_rate_segments_and_slots(self):
        self.check("progress_segments")

    def test_columns_entries_move_toggle_width(self):
        self.check("columns")

    def test_toolbar_layout_sizes_and_reorder(self):
        self.check("toolbar")

    def test_category_strip_and_silent_empty_name(self):
        self.check("category")

    def test_drop_target_model(self):
        self.check("drop_target")

    def test_export_import_round_trip_exact_formats(self):
        self.check("export_import")

    def test_import_is_tolerant_and_counts_skips(self):
        self.check("import_tolerant")

    def test_help_topics_exact_python_texts(self):
        self.check("help_topics")

    def test_font_size_rule_and_defaults(self):
        self.check("font")

    def test_header_structure_no_store_no_messagebox(self):
        text = (ROOT / "native" / "ui_dialogs2.h").read_text(encoding="utf-8")
        low = text.lower()
        # Custom windows following the ui_dialogs.h pattern: modal
        # dialogs register once, disable the parent and consume WM_QUIT;
        # drop target is topmost; font uses CHOOSEFONTW with fallback.
        for needle in ("mydmnativebatchdialog",
                       "mydmnativefilepropertiesdialog",
                       "mydmnativeprogressdialog",
                       "mydmnativecolumns", "mydmnativetoolbar",
                       "mydmnativecategorydialog", "mydmnativedroptarget",
                       "mydmnativehelpdialog", "mydmnativefontdialog",
                       "mydmnativesegmentbar",
                       "postquitmessage", "enablewindow(parent, false)",
                       "enablewindow(parent, true)", "wm_close",
                       "isdialogmessagew", "registerclassw",
                       "ws_ex_topmost", "choosefontw",
                       "commdlgextendederror", "mydmnativesegmentbar"):
            self.assertIn(needle, low)
        for banned in ("messageboxw(", "sqlite3", "store::", "winhttp"):
            self.assertNotIn(banned, low)
        # Exact Python labels/wording carried by the dialogs.
        for label in ("Add batch download",
                      "Start immediately (otherwise add paused)",
                      "Pattern range must be numbers.",
                      "Use a range of at most 10,000 URLs.",
                      "Enter at least one HTTP(S) URL.",
                      "File Properties", "Save To:", "Description:",
                      "The web page from which this file was obtained:",
                      "Move", "Open", "Referer:", "Last try:", "Result:",
                      "Details:",
                      "Download status", "Speed Limiter",
                      "Options on completion", "<< Hide details",
                      "Show details >>", "Pause", "Cancel",
                      "Customize columns", "Show / Hide", "Move up",
                      "Move down", "Width:",
                      "Customize toolbar", "Large Buttons",
                      "Small Buttons", "Default size",
                      "Category Properties", "Folder is relative",
                      "MyDM drop target", "Add downloads",
                      "Choose Font", "Font family:", "Point size:",
                      "Enter a size between 6 and 32.",
                      "MyDM Help", "Tip of the Day", "Tell a Friend"):
            self.assertIn(label, text)


if __name__ == "__main__":
    unittest.main()
