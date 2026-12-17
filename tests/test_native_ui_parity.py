"""Isolated C++ tests for native/ui_parity.h pure dialog/decision models.

Compiles only the header as an ordinary C++17 translation unit (no Win32,
no network, no running MyDM). Scenarios are drawn from the live Python
flows: _check_duplicate/DuplicateDialog (app/main.py:2848-2882, 518-553),
show_file_info/FileInfoDialog/_add_capture routing (app/main.py:2884-2936,
332-515; app/ipc.py:221-251), and OptionsDialog._ok/ConfigStore.validate
(app/dialogs.py:353-396; app/config_store.py:99-144).
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "ui_parity.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace ui_parity;

bool has_issue(const OptionsResult& r, OptionIssueCode code) {
    return r.has_code(code);
}

void duplicate_none_and_disk() {
    std::vector<ExistingDownload> rows;
    DuplicateCandidate c;
    c.url = "https://example.org/movie.mp4";
    c.filename = "movie.mp4";
    c.dest_dir = "C:\\DL";
    // No clash at all: Python returns the filename unchanged.
    auto d = classify_duplicate(rows, c, false);
    assert(d.kind == DuplicateKind::none && !d.prompt_required);
    auto o = apply_duplicate_choice(d, DuplicateChoice::cancel);
    assert(o.proceed && o.final_filename == "movie.mp4");  // no prompt: choice moot

    // On disk only: Python auto-numbers via unique_path, no prompt.
    rows.push_back({7, "https://other.org/x", "other.mp4", "C:\\Else\\other.mp4",
                    "", "completed", "", 1});
    auto disk = classify_duplicate(rows, c, true,
                                   {"C:\\DL\\movie (1).mp4"});
    assert(disk.kind == DuplicateKind::on_disk_conflict && !disk.prompt_required);
    auto od = apply_duplicate_choice(disk, DuplicateChoice::overwrite);
    assert(od.proceed && od.final_filename == "movie (2).mp4");
    assert(od.remove_ids.empty() && !od.remove_on_disk_file);
}

void duplicate_in_list_same_url_completed_active() {
    std::vector<ExistingDownload> rows = {
        {1, "https://a.org/movie.mp4", "movie.mp4", "C:\\DL\\movie.mp4", "",
         "completed", "https://page.example/watch", 55},
        {2, "https://b.org/movie.mp4", "Movie.MP4", "", "c:/dl/",
         "downloading", "", 0},
        {3, "https://c.org/movie.mp4", "movie.mp4", "D:\\Else\\movie.mp4", "",
         "queued", "", 0},
    };
    DuplicateCandidate c;
    c.url = "https://a.org/movie.mp4/";  // trailing slash ignored by Python
    c.filename = "movie.mp4";
    c.dest_dir = "C:\\dl";
    auto d = classify_duplicate(rows, c, true);
    assert(d.kind == DuplicateKind::in_list_duplicate && d.prompt_required);
    assert(d.match_ids.size() == 2 && d.match_ids[0] == 1 && d.match_ids[1] == 2);
    assert(d.same_url && d.prompt_kind == DuplicatePromptKind::same_url);
    assert(d.has_completed_match && d.has_active_match);
    // DuplicateDialog rows come from matches[0]; Source prefers source_url.
    assert(d.display_name == "movie.mp4");
    assert(d.display_source == "https://page.example/watch");
    assert(d.display_size == 55);
}

void duplicate_same_name_and_choices() {
    std::vector<ExistingDownload> rows = {
        {5, "https://a.org/movie.mp4", "movie.mp4", "C:\\DL\\movie.mp4", "",
         "paused", "", 10},
        // Python's numbered branch builds `known` from EVERY task joined to
        // dest_dir, so this other-dir row still blocks "movie (1).mp4".
        {6, "https://z.org/m1", "movie (1).mp4", "E:\\Else\\m.mp4", "",
         "completed", "", 0},
    };
    DuplicateCandidate c;
    c.url = "https://other.org/different.mp4";
    c.filename = "movie.mp4";
    c.dest_dir = "C:\\DL";
    auto d = classify_duplicate(rows, c, true);
    assert(d.prompt_kind == DuplicatePromptKind::same_name && !d.same_url);
    assert(d.suggested_numbered_filename == "movie (2).mp4");

    auto cancel = apply_duplicate_choice(d, DuplicateChoice::cancel);
    assert(!cancel.proceed);

    auto numbered = apply_duplicate_choice(d, DuplicateChoice::numbered);
    assert(numbered.proceed && numbered.final_filename == "movie (2).mp4");
    assert(numbered.remove_ids.empty());

    // Overwrite removes ALL matches (any status) and the on-disk file;
    // the other-dir "movie (1).mp4" row is not a match, so it stays.
    auto over = apply_duplicate_choice(d, DuplicateChoice::overwrite);
    assert(over.proceed && over.final_filename == "movie.mp4");
    assert(over.remove_ids.size() == 1 && over.remove_ids[0] == 5);
    assert(over.remove_on_disk_file);
}

void duplicate_numbered_multipart() {
    std::vector<ExistingDownload> rows = {
        {9, "https://a.org/a.tar.gz", "a.tar.gz", "C:\\DL\\a.tar.gz", "",
         "completed", "", 3},
    };
    DuplicateCandidate c;
    c.url = "https://a.org/a.tar.gz";
    c.filename = "a.tar.gz";
    c.dest_dir = "C:\\DL";
    auto d = classify_duplicate(rows, c, false);
    // core/utils.py split_extension keeps ".tar.gz" as one extension.
    assert(d.suggested_numbered_filename == "a (1).tar.gz");
}

CaptureForPrompt base_file_info() {
    CaptureForPrompt c;
    c.url = "https://cdn.example.org/v.mp4";
    c.filename = "My Video?.mp4";
    c.source_url = "https://page.example/watch";
    c.referer = "https://page.example/watch";
    c.category = "General";
    c.queue = "Fast";
    c.request_headers = {{"Cookie", "session=secret"},
                         {"Authorization", "Bearer secret"},
                         {"User-Agent", "BrowserUA"},
                         {"X-Evil", "nope"},
                         {"Referer", "https://ref.example/"}};
    c.has_dedicated_cookies = true;
    c.description = "  some description  ";
    return c;
}

void capture_file_info_prompt() {
    CapturePromptSettings s;  // show_file_info=true, queue panel off
    s.download_dir = "C:\\DL";
    auto c = base_file_info();
    auto d = decide_capture_prompt(c, s, CaptureChannel::file_info, "C:\\DL",
                                   "General");
    assert(d.action == CapturePromptAction::prompt_required);
    assert(d.route == CaptureRoute::prompt_file_info);
    const PromptFields& f = d.fields;
    assert(f.filename == "My Video_.mp4");  // sanitized, '?' -> '_'
    assert(f.dest_path == "C:\\DL\\My Video_.mp4");
    // General + inferred General + source page present -> "Video"
    // (show_file_info category inference, app/main.py:2895-2900).
    assert(f.category == "Video");
    // No queue panel: queue is forced to Default and not editable.
    assert(f.queue == "Default" && !f.queue_editable);
    assert(f.remember_editable && !f.url_editable);
    assert(f.probe_size_on_prompt && !f.size_known);
    assert(f.referer_to_replay == "https://page.example/watch");
    assert(f.source_url_to_store == "https://page.example/watch");
    assert(f.has_dedicated_cookies);
    // Credentials never enter prompt defaults.
    assert(f.safe_headers.count("cookie") == 0);
    assert(f.safe_headers.count("authorization") == 0);
    assert(f.safe_headers.count("x-evil") == 0);
    assert(f.safe_headers.at("user-agent") == "BrowserUA");
    for (const auto& kv : f.safe_headers)
        assert(kv.second.find("secret") == std::string::npos);

    // Queue panel on: caller queue becomes editable.
    CapturePromptSettings sp = s;
    sp.show_queue_panel = true;
    auto dq = decide_capture_prompt(c, sp, CaptureChannel::file_info,
                                    "C:\\DL", "Music");
    assert(dq.fields.queue == "Fast" && dq.fields.queue_editable);
    assert(dq.fields.category == "Music");  // inferred beats Video fallback

    // Explicit category is kept as supplied.
    CaptureForPrompt c2 = c;
    c2.category = "Documents";
    auto dd = decide_capture_prompt(c2, s, CaptureChannel::file_info,
                                    "C:\\DL", "Music");
    assert(dd.fields.category == "Documents");

    // Empty filename in the dialog defaults to "download.mp4".
    CaptureForPrompt c3 = c;
    c3.filename = "";
    auto d3 = decide_capture_prompt(c3, s, CaptureChannel::file_info,
                                    "C:\\DL", "General");
    assert(d3.fields.filename == "download.mp4");
}

void capture_bypass_and_direct() {
    CaptureForPrompt c;
    c.url = "https://cdn.example.org/dir/clip.mkv?token=1";
    c.filename = "";
    CapturePromptSettings off;
    off.show_file_info = false;
    off.download_dir = "C:\\DL";
    auto bypass = decide_capture_prompt(c, off, CaptureChannel::file_info,
                                        "C:\\DL", "Archives");
    assert(bypass.action == CapturePromptAction::auto_accept_start);
    assert(bypass.route == CaptureRoute::bypass_auto_start);
    assert(bypass.fields.filename == "clip.mkv");  // filename_from_url path
    assert(bypass.fields.category == "Compressed");  // destination_for mapping
    assert(!bypass.fields.remember_editable);

    // Direct enqueue channels NEVER prompt, whatever show_file_info or the
    // observed/manual flags say (IPCServer._add_capture).
    CapturePromptSettings on;
    on.download_dir = "C:\\DL";
    CaptureForPrompt co = c;
    co.filename = "clip.mkv";
    co.observed = true;
    co.manual = false;
    co.tab_title = std::string(300, 't');
    auto direct = decide_capture_prompt(co, on, CaptureChannel::direct_enqueue,
                                        "C:\\DL\\Video", "Video");
    assert(direct.action == CapturePromptAction::auto_accept_start);
    assert(direct.route == CaptureRoute::direct_enqueue_auto);
    assert(direct.fields.category == "General");  // _add_capture hardcodes it
    assert(direct.fields.description.size() == 200);  // tabTitle[:200]
    assert(direct.fields.queue == "Default");

    CaptureForPrompt cm = co;
    cm.observed = false;
    cm.manual = true;  // explicit context-menu enqueue: still direct
    auto manual = decide_capture_prompt(cm, on, CaptureChannel::direct_enqueue,
                                        "C:\\DL", "General");
    assert(manual.auto_accepted());
}

void capture_rejects() {
    CapturePromptSettings s;
    s.download_dir = "C:\\DL";
    CaptureForPrompt bad = base_file_info();
    bad.url = "ftp://cdn.example.org/v.mp4";
    auto d = decide_capture_prompt(bad, s, CaptureChannel::file_info);
    assert(d.action == CapturePromptAction::auto_reject &&
           d.reason == CaptureRejectReason::invalid_url);

    CaptureForPrompt blocked = base_file_info();
    blocked.policy_allowed = false;
    auto dp = decide_capture_prompt(blocked, s, CaptureChannel::file_info);
    assert(dp.action == CapturePromptAction::auto_reject &&
           dp.reason == CaptureRejectReason::policy_blocked);

    // Native preview engine rejects stream manifests (allow_manifest=false).
    CaptureForPrompt m = base_file_info();
    m.mime_type = "application/vnd.apple.mpegurl";
    auto dm = decide_capture_prompt(m, s, CaptureChannel::file_info);
    assert(dm.action == CapturePromptAction::auto_reject &&
           dm.reason == CaptureRejectReason::unsupported_manifest);
    CapturePromptSettings sm = s;
    sm.manifests_supported = true;
    auto dm2 = decide_capture_prompt(m, sm, CaptureChannel::file_info,
                                     "C:\\DL", "Video");
    assert(dm2.action == CapturePromptAction::prompt_required);

    CaptureForPrompt m3 = base_file_info();
    m3.url = "https://cdn.example.org/list.m3u8?tok=1";
    m3.mime_type = "";
    auto dm3 = decide_capture_prompt(m3, s, CaptureChannel::direct_enqueue);
    assert(dm3.reason == CaptureRejectReason::unsupported_manifest);

    CaptureForPrompt m4 = base_file_info();
    m4.has_manifest = true;
    auto dm4 = decide_capture_prompt(m4, s, CaptureChannel::direct_enqueue);
    assert(dm4.reason == CaptureRejectReason::unsupported_manifest);
}

void capture_apply_choices() {
    CapturePromptSettings s;
    s.download_dir = "C:\\DL";
    auto c = base_file_info();
    auto d = decide_capture_prompt(c, s, CaptureChannel::file_info, "C:\\DL",
                                   "General");
    PromptFields edited = d.fields;
    edited.dest_path = "D:\\Movies\\Renamed?.mp4";
    edited.description = "  trimmed  ";

    auto started = apply_capture_prompt_choice(
        d, CapturePromptChoice::start, edited, true);
    assert(started.proceed && started.start_now && !started.paused);
    assert(started.final_filename == "Renamed_.mp4");  // Save As basename
    assert(started.dest_dir == "D:\\Movies");
    assert(started.description == "trimmed");
    assert(started.category == "Video" && started.queue == "Default");
    assert(started.remember_category_path);
    assert(started.headers_to_replay.at("referer") ==
           "https://page.example/watch");
    assert(started.headers_to_replay.count("cookie") == 0);
    assert(started.has_dedicated_cookies);  // caller adds Cookie itself

    auto later = apply_capture_prompt_choice(d, CapturePromptChoice::later,
                                             d.fields);
    assert(later.proceed && later.paused && !later.start_now);
    assert(!later.remember_category_path);

    auto cancelled = apply_capture_prompt_choice(
        d, CapturePromptChoice::cancel, d.fields, true);
    assert(!cancelled.proceed);

    // Bypass auto-accept forces "start" even if cancel is passed.
    CapturePromptSettings off;
    off.show_file_info = false;
    auto auto_d = decide_capture_prompt(c, off, CaptureChannel::file_info,
                                        "C:\\DL", "Video");
    auto forced = apply_capture_prompt_choice(
        auto_d, CapturePromptChoice::cancel, auto_d.fields);
    assert(forced.proceed && forced.start_now);
}

OptionsInput valid_options() {
    OptionsInput in;
    in.download_dir = "C:\\DL";
    in.temp_dir = "C:\\Temp";
    return in;
}

void options_defaults_and_clamps() {
    auto r = validate_options(valid_options());
    assert(r.valid() && r.issues.empty());
    assert(r.normalized.max_concurrent == 3 && r.normalized.threads == 8);
    assert(r.normalized.global_speed_bytes == 0);
    assert(r.normalized.theme == "dark" &&
           r.normalized.progress_view == "normal");

    OptionsInput in = valid_options();
    in.max_concurrent = 99;   // native clamp is 1..8 (Python allows 16)
    in.threads = 64;
    in.global_speed_bytes = -5;
    auto rc = validate_options(in);
    assert(rc.valid());  // clamps are warnings, not errors
    assert(rc.normalized.max_concurrent == 8);
    assert(rc.normalized.threads == 32);
    assert(rc.normalized.global_speed_bytes == 0);
    assert(has_issue(rc, OptionIssueCode::value_clamped));
    assert(has_issue(rc, OptionIssueCode::speed_negative_clamped));

    in.max_concurrent = 0;
    in.threads = -2;
    auto r0 = validate_options(in);
    assert(r0.normalized.max_concurrent == 1 && r0.normalized.threads == 1);

    in.global_speed_bytes = (std::int64_t{1} << 30) + 1024;
    auto rcap = validate_options(in);
    assert(rcap.normalized.global_speed_bytes == (std::int64_t{1} << 30));

    // Effective speed is 0 while the limiter is off (settings() re-apply).
    in = valid_options();
    in.global_speed_bytes = 102400;
    in.speed_limiter_on = false;
    auto roff = validate_options(in);
    assert(roff.normalized.effective_global_speed_bytes == 0);
    in.speed_limiter_on = true;
    auto ron = validate_options(in);
    assert(ron.normalized.effective_global_speed_bytes == 102400);

    // KB/s dialog conversions (dialogs.py:158-159, 357).
    assert(global_speed_kb_to_bytes(10) == 10240);
    assert(global_speed_kb_to_bytes(-3) == 0);
    assert(global_speed_bytes_to_kb(10240) == 10);
    assert(global_speed_bytes_to_kb(2560) == 2);  // Python round(2.5) == 2
}

void options_folders_proxy_ua() {
    OptionsInput in = valid_options();
    in.download_dir = "   ";
    auto r = validate_options(in);
    assert(!r.valid() && has_issue(r, OptionIssueCode::empty_download_dir));

    in = valid_options();
    in.temp_dir = "";
    assert(!validate_options(in).valid());  // required by default (Options OK)
    assert(has_issue(validate_options(in), OptionIssueCode::empty_temp_dir));
    in.temp_dir_required = false;  // native load path: empty temp is legal
    assert(validate_options(in).valid());

    auto proxy_ok = [&](const std::string& p) {
        OptionsInput x = valid_options();
        x.proxy_url = p;
        return validate_options(x);
    };
    assert(proxy_ok("Proxy.Example.COM:8080").normalized.proxy_url ==
           "http://proxy.example.com:8080");
    assert(proxy_ok("https://127.0.0.1:3128").normalized.proxy_url ==
           "https://127.0.0.1:3128");
    assert(proxy_ok("http://[::1]:8080").normalized.proxy_url ==
           "http://[::1]:8080");
    assert(proxy_ok("").valid());
    auto badport = proxy_ok("http://proxy.example.com:99999");
    assert(!badport.valid() &&
           has_issue(badport, OptionIssueCode::invalid_proxy_port));
    assert(badport.normalized.proxy_url.empty());
    assert(has_issue(proxy_ok("http://proxy.example.com:abc"),
                     OptionIssueCode::invalid_proxy_port));
    assert(has_issue(proxy_ok("http://user:pass@proxy.example.com:8080"),
                     OptionIssueCode::invalid_proxy));
    assert(has_issue(proxy_ok("ftp://proxy.example.com:21"),
                     OptionIssueCode::invalid_proxy));
    assert(has_issue(proxy_ok("http://proxy.example.com/path"),
                     OptionIssueCode::invalid_proxy));
    assert(has_issue(proxy_ok("http://bad_host:8080"),
                     OptionIssueCode::invalid_proxy));

    OptionsInput bp = valid_options();
    bp.proxy_bypass = "localhost; 127.0.0.1, *.Internal";
    assert(validate_options(bp).normalized.proxy_bypass ==
           "localhost;127.0.0.1;*.internal");

    OptionsInput ua = valid_options();
    ua.manual_user_agent = "MyAgent/1.0\r\nX-Evil: 1";
    auto rua = validate_options(ua);
    assert(!rua.valid() &&
           has_issue(rua, OptionIssueCode::control_characters));
    assert(rua.normalized.manual_user_agent.find('\r') == std::string::npos);
    assert(rua.normalized.manual_user_agent.find('\n') == std::string::npos);

    ua.manual_user_agent = std::string(3000, 'a');
    auto rlong = validate_options(ua);
    assert(rlong.valid());  // warning only
    assert(has_issue(rlong, OptionIssueCode::user_agent_too_long));
    assert(rlong.normalized.manual_user_agent.size() == 2048);
}

void options_theme_progress_hosts() {
    OptionsInput in = valid_options();
    in.theme = "LIGHT";
    in.progress_view = "none";
    auto r = validate_options(in);
    assert(r.normalized.theme == "light" &&
           r.normalized.progress_view == "none" && r.issues.empty());

    in.theme = "blue";
    in.progress_view = "tiny";
    auto rb = validate_options(in);
    assert(rb.normalized.theme == "dark");
    assert(rb.normalized.progress_view == "normal");
    assert(has_issue(rb, OptionIssueCode::invalid_theme));
    assert(has_issue(rb, OptionIssueCode::invalid_progress_view));
    assert(rb.valid());  // both defaulted with warnings

    in = valid_options();
    in.host_threads = std::map<std::string, std::int64_t>{
        {"Example.COM", 99}, {"bad host", 5}, {"", 3}, {"ok.org", 0}};
    auto rh = validate_options(in);
    assert(rh.normalized.host_threads.size() == 2);
    assert(rh.normalized.host_threads.at("example.com") == 32);
    assert(rh.normalized.host_threads.at("ok.org") == 1);
    assert(has_issue(rh, OptionIssueCode::host_thread_entry_dropped));

    // dialogs._parse_hosts semantics: skip bad lines, clamp 1..32.
    auto parsed = parse_host_threads_text(
        "a.com=4\nbadline\nb.com=99\nc.com=oops\n d.com = 2 ");
    assert(parsed.size() == 3);
    assert(parsed.at("a.com") == 4 && parsed.at("b.com") == 32 &&
           parsed.at("d.com") == 2);
}

void options_categories() {
    std::vector<NormalizedCategory> cats;
    std::string json_out;
    std::vector<OptionIssue> issues;
    std::string text =
        "[{\"name\":\"Video\",\"folder\":\"Video\",\"extensions\":\".MP4 mkv\"},"
        "{\"name\":\"Bad\",\"folder\":\"..\\\\escape\",\"extensions\":\"xyz\"},"
        "{\"name\":\"Manual\",\"folder\":\"ManualStuff\"},"
        "{\"name\":\"video\",\"folder\":\"V2\",\"extensions\":\"avi\"},"
        "{\"name\":\"Typed\",\"folder\":5,\"extensions\":\"zip\"},"
        "42,"
        "{\"folder\":\"NoName\",\"extensions\":\"pdf\"}]";
    assert(validate_categories_json(text, cats, json_out, issues));
    assert(cats.size() == 4);
    assert(cats[0].name == "Video" && cats[0].extensions == "mp4 mkv");
    assert(cats[1].folder == "Bad");  // unsafe folder -> category name
    assert(cats[3].name == "Typed" && cats[3].folder.empty());
    assert(json_out.find("\"folder\":\"Bad\"") != std::string::npos);
    bool saw_unsafe = false, saw_nocrit = false, saw_drop = false;
    for (const auto& i : issues) {
        saw_unsafe |= i.code == OptionIssueCode::category_folder_unsafe;
        saw_nocrit |= i.code == OptionIssueCode::category_no_criteria;
        saw_drop |= i.code == OptionIssueCode::category_entry_dropped;
    }
    assert(saw_unsafe && saw_nocrit && saw_drop);

    // Python persisted dict shape must be converted; native rejects it.
    issues.clear();
    assert(!validate_categories_json("{\"Video\":{\"folder\":\"Video\"}}",
                                     cats, json_out, issues));
    issues.clear();
    assert(!validate_categories_json("{bad", cats, json_out, issues));
    issues.clear();
    assert(validate_categories_json("", cats, json_out, issues));
    assert(cats.empty() && json_out.empty() && issues.empty());

    // Through validate_options: dict shape is a save-blocking error.
    OptionsInput in = valid_options();
    in.categories_json = "{\"Video\":{\"folder\":\"Video\"}}";
    auto r = validate_options(in);
    assert(!r.valid() &&
           has_issue(r, OptionIssueCode::invalid_categories_json));
    assert(r.normalized.categories.empty());
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "duplicate_none_disk") duplicate_none_and_disk();
    else if (name == "duplicate_same_url") duplicate_in_list_same_url_completed_active();
    else if (name == "duplicate_choices") duplicate_same_name_and_choices();
    else if (name == "duplicate_multipart") duplicate_numbered_multipart();
    else if (name == "capture_prompt") capture_file_info_prompt();
    else if (name == "capture_bypass_direct") capture_bypass_and_direct();
    else if (name == "capture_rejects") capture_rejects();
    else if (name == "capture_apply") capture_apply_choices();
    else if (name == "options_defaults") options_defaults_and_clamps();
    else if (name == "options_proxy_ua") options_folders_proxy_ua();
    else if (name == "options_theme_hosts") options_theme_progress_hosts();
    else if (name == "options_categories") options_categories();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUiParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-ui-parity-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "parity.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "parity.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I",
             str(ROOT / "native"), str(source), "-o", str(cls.exe)],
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

    def test_duplicate_none_and_on_disk_auto_number(self):
        self.check("duplicate_none_disk")

    def test_duplicate_in_list_same_url_completed_and_active(self):
        self.check("duplicate_same_url")

    def test_duplicate_same_name_cancel_numbered_overwrite(self):
        self.check("duplicate_choices")

    def test_duplicate_numbered_multipart_extension(self):
        self.check("duplicate_multipart")

    def test_capture_file_info_prompt_fields(self):
        self.check("capture_prompt")

    def test_capture_bypass_and_direct_enqueue_never_prompt(self):
        self.check("capture_bypass_direct")

    def test_capture_rejects_invalid_policy_manifest(self):
        self.check("capture_rejects")

    def test_capture_apply_start_later_cancel(self):
        self.check("capture_apply")

    def test_options_defaults_and_clamps(self):
        self.check("options_defaults")

    def test_options_folders_proxy_and_user_agent(self):
        self.check("options_proxy_ua")

    def test_options_theme_progress_and_host_threads(self):
        self.check("options_theme_hosts")

    def test_options_categories_json_shape(self):
        self.check("options_categories")

    def test_header_is_pure_no_win32_or_network(self):
        text = (ROOT / "native" / "ui_parity.h").read_text(encoding="utf-8")
        for banned in ("windows.h", "winhttp", "winsock",
                       "CreateWindow", "MessageBox", "sqlite3.h"):
            self.assertNotIn(banned, text.lower())


if __name__ == "__main__":
    unittest.main()
