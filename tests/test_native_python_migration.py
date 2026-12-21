"""Native Python-profile migration planner (native/python_migration.h).

Policy-only C++ harness compiled with zig, mirroring
tests/test_native_category_migration.py. Expected shapes are tied to the
live Python code: app/config_store.py DEFAULTS/validate(),
app/main.py _config_defaults/_apply_categories/COLUMNS/sort keys,
app/dialogs.py proxy/site-login/sound fields, app/config_store queues dict,
core/state.py downloads schema/JOB_COLUMNS, and the native_settings keys /
resume rules actually read in native/main.cpp. Never opens a real database
or a real Python profile.
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.config_store import DEFAULTS as PYTHON_DEFAULTS  # noqa: E402
from core.state import JOB_COLUMNS  # noqa: E402

HARNESS = r"""
#include "python_migration.h"
#include <cassert>
#include <iostream>
#include <string>
#include <vector>
using namespace python_migration;

namespace {

std::string setting(const ConfigPlan& p, const char* key) {
    auto it = p.settings.find(key);
    return it == p.settings.end() ? std::string("<missing>") : it->second;
}
bool has(const ConfigPlan& p, WarningKind kind, const char* field = "") {
    for (const auto& w : p.warnings)
        if (w.kind == kind && (*field == '\0' || w.field == field)) return true;
    return false;
}
bool has(const std::vector<MigrationWarning>& warnings, WarningKind kind,
         const char* field = "") {
    for (const auto& w : warnings)
        if (w.kind == kind && (*field == '\0' || w.field == field)) return true;
    return false;
}
bool contains(const std::string& haystack, const std::string& needle) {
    return haystack.find(needle) != std::string::npos;
}
std::string all_strings(const ConfigPlan& p) {
    std::string out;
    for (const auto& e : p.settings) out += e.first + "=" + e.second + "\n";
    for (const auto& e : p.preserved_unknown) out += e.first + "=" + e.second + "\n";
    for (const auto& w : p.warnings) out += w.field + ":" + w.message + "\n";
    return out;
}

std::string full_config() {
    return R"JSON({
  "schema_version": 1,
  "download_dir": "C:\\Users\\Test\\Downloads",
  "threads": 12,
  "max_concurrent": 5,
  "port": 21000,
  "global_speed": 1048576,
  "temp_dir": "C:\\Users\\Test\\AppData\\Local\\Temp\\MyDM",
  "show_completion_notification": false,
  "show_file_info": false,
  "progress_view": "minimized",
  "show_queue_panel": true,
  "clipboard_monitor": false,
  "launch_on_startup": true,
  "force_key": "alt",
  "prevent_key": "ctrl",
  "allowed_extensions": "zip pdf",
  "blocked_sites": "*.spam.example",
  "blocked_urls": "*track*",
  "host_threads": {"example.com": 4, "*.cdn.example.com": "2"},
  "remember_category": false,
  "server_file_date": true,
  "ignore_last_modified": true,
  "manual_user_agent": "MyDM Test Agent/1.0",
  "proxy_url": "http://proxy.example.com:8080",
  "proxy_bypass": "localhost;127.0.0.1",
  "site_logins": [{"url": "https://example.com", "user": "alice",
                   "blob": "BLOBSECRET123"}],
  "sounds": {"completed": "C:\\sounds\\done.wav", "error": "C:\\sounds\\err.wav"},
  "queues": {"Default": 5, "Night": 2},
  "categories": {
    "Video": {"folder": "Video", "extensions": "mp4 mkv"},
    "Custom": {"folder": "Special", "extensions": "xyz"}
  },
  "sort_column": "size",
  "sort_ascending": false,
  "show_categories": false,
  "theme": "light",
  "column_order": ["name", "size", "status", "rate", "eta"],
  "column_visible": ["name", "size", "status", "rate"],
  "column_widths": {"name": 300, "size": 120, "rate": 90},
  "toolbar_scale": 1.25,
  "toolbar_buttons": ["Add", "Resume"],
  "toolbar_order": ["Add", "Pause", "Resume"],
  "show_details": true,
  "window_geometry": "1200x800+40+30",
  "selected_queue": "Night",
  "speed_limiter_on": true,
  "show_drop_target": true,
  "double_click_action": "folder",
  "update_feed": "https://updates.example.com/feed.json",
  "update_channel": "stable",
  "auto_check_updates": true,
  "last_update_check": 1700000000,
  "skipped_version": "1.0.1"
})JSON";
}

void full_config_golden() {
    ConfigPlan p = convert_python_config_text(full_config());
    assert(p.ok);
    assert(setting(p, "download_dir") == "C:\\Users\\Test\\Downloads");
    assert(setting(p, "threads") == "12");
    assert(setting(p, "max_concurrent") == "5");
    assert(setting(p, "port") == "21000");
    assert(setting(p, "global_speed") == "1048576");
    assert(setting(p, "speed_limiter_on") == "1");
    assert(setting(p, "temp_dir") ==
           "C:\\Users\\Test\\AppData\\Local\\Temp\\MyDM");
    // Python singular -> native plural key.
    assert(setting(p, "show_completion_notifications") == "0");
    assert(p.settings.count("show_completion_notification") == 0);
    assert(setting(p, "show_file_info") == "0");
    assert(setting(p, "progress_view") == "minimized");
    assert(setting(p, "show_queue_panel") == "1");
    assert(setting(p, "clipboard_monitor") == "0");
    assert(setting(p, "launch_on_startup") == "1");
    assert(setting(p, "force_key") == "alt");
    assert(setting(p, "prevent_key") == "ctrl");
    assert(setting(p, "allowed_extensions") == "zip pdf");
    assert(setting(p, "blocked_sites") == "*.spam.example");
    assert(setting(p, "blocked_urls") == "*track*");
    assert(setting(p, "host_threads") ==
           R"JSON({"*.cdn.example.com":2,"example.com":4})JSON");
    assert(setting(p, "remember_category") == "0");
    assert(setting(p, "server_file_date") == "1");
    assert(setting(p, "ignore_last_modified") == "1");
    assert(setting(p, "manual_user_agent") == "MyDM Test Agent/1.0");
    assert(setting(p, "proxy_url") == "http://proxy.example.com:8080");
    assert(setting(p, "proxy_bypass") == "localhost;127.0.0.1");
    assert(setting(p, "site_logins") ==
           R"JSON([{"url":"https://example.com","user":"alice"}])JSON");
    assert(setting(p, "sounds") ==
           R"JSON({"completed":"C:\\sounds\\done.wav","error":"C:\\sounds\\err.wav"})JSON");
    assert(setting(p, "sort_column") == "size");  // Python key emitted as-is
    assert(setting(p, "sort_ascending") == "0");
    assert(setting(p, "show_categories") == "0");
    assert(setting(p, "theme") == "light");
    // Input order preserved; missing canonical keys (date, desc) appended.
    assert(setting(p, "column_order") ==
           R"JSON(["name","size","status","rate","eta","date","desc"])JSON");
    assert(setting(p, "column_layout_version") == "python7_v1");
    // eta not in column_visible -> absent from the visible list.
    assert(setting(p, "column_visible") ==
           R"JSON(["name","size","status","rate"])JSON");
    assert(setting(p, "column_widths") ==
           R"JSON({"name":300,"size":120,"rate":90,"desc":180})JSON");
    assert(setting(p, "pinned_name_width") == "210");
    assert(setting(p, "toolbar_buttons") == R"JSON(["Add","Resume"])JSON");
    assert(setting(p, "toolbar_order") == R"JSON(["Add","Pause","Resume"])JSON");
    assert(setting(p, "toolbar_scale") == "1.25");
    assert(setting(p, "show_details") == "1");
    assert(setting(p, "window_geometry") == "1200x800+40+30");
    assert(setting(p, "window_rect") == "40,30,1200,800,0");
    assert(setting(p, "selected_queue") == "Night");
    assert(setting(p, "show_drop_target") == "1");
    assert(setting(p, "double_click_action") == "folder");
    assert(setting(p, "update_feed") ==
           "https://updates.example.com/feed.json");
    assert(setting(p, "update_channel") == "stable");
    assert(setting(p, "auto_check_updates") == "1");
    assert(setting(p, "last_update_check") == "1700000000");
    assert(setting(p, "skipped_version") == "1.0.1");
    // Queues: Default first then alphabetical, never running.
    assert(p.queues.size() == 2);
    assert(p.queues[0].name == "Default" && p.queues[0].max_active == 5 &&
           !p.queues[0].running);
    assert(p.queues[1].name == "Night" && p.queues[1].max_active == 2 &&
           !p.queues[1].running);
    // The site-login blob is dropped as a secret, counted, never emitted.
    assert(has(p, WarningKind::dropped_secret, "site_logins[0]"));
    assert(!contains(all_strings(p), "BLOBSECRET123"));
}

void categories_golden() {
    ConfigPlan p = convert_python_config_text(R"JSON({
      "categories": {
        "Video": {"folder": "VideosHD", "extensions": "mp4"},
        "Custom": {"folder": "Special", "extensions": ".XYZ xyz"}
      }
    })JSON");
    assert(p.ok);
    std::string cats = setting(p, "categories");
    assert(cats.rfind("[", 0) == 0 && cats.back() == ']');
    // Dict overlay: Video replaced, other Python defaults present, custom last.
    assert(contains(cats, R"JSON("name":"Video","folder":"VideosHD","extensions":"mp4")JSON"));
    assert(contains(cats, R"JSON("name":"Compressed")JSON"));
    assert(contains(cats, R"JSON("name":"Custom","folder":"Special","extensions":"xyz")JSON"));
    assert(cats.find("Custom") > cats.find("Video"));
    // Absent categories expand like Python {} (six defaults), never "[]".
    ConfigPlan absent = convert_python_config_text("{}");
    assert(absent.ok && setting(absent, "categories") != "[]" &&
           setting(absent, "categories").size() > 100);
}

void clamps_and_enums() {
    ConfigPlan p = convert_python_config_text(R"JSON({
      "threads": 99, "max_concurrent": 16, "port": 70000,
      "global_speed": -5, "toolbar_scale": 3.0,
      "theme": "neon", "progress_view": "huge", "double_click_action": "explode",
      "pinned_name_width": 10, "sort_column": "date"
    })JSON");
    assert(p.ok);
    assert(setting(p, "threads") == "32");
    assert(setting(p, "max_concurrent") == "8");  // Python 16 -> native 8
    assert(setting(p, "port") == "65535");
    assert(setting(p, "global_speed") == "0");
    assert(setting(p, "toolbar_scale") == "2");
    assert(setting(p, "theme") == "dark");
    assert(setting(p, "progress_view") == "normal");
    assert(setting(p, "double_click_action") == "properties");
    assert(setting(p, "pinned_name_width") == "80");
    assert(setting(p, "sort_column") == "date");  // native sorts by date now
    assert(has(p, WarningKind::clamped, "max_concurrent"));
    assert(has(p, WarningKind::clamped, "threads"));
    assert(has(p, WarningKind::clamped, "global_speed"));
    assert(has(p, WarningKind::unsupported_value, "theme"));
    assert(has(p, WarningKind::unsupported_value, "progress_view"));
    assert(has(p, WarningKind::unsupported_value, "double_click_action"));
    assert(!has(p, WarningKind::no_native_equivalent, "sort_column"));
    // Proxy host/port assembly fallback.
    ConfigPlan proxy = convert_python_config_text(R"JSON({
      "proxy_host": "proxy.local", "proxy_port": 3128, "proxy_scheme": "https"
    })JSON");
    assert(setting(proxy, "proxy_url") == "https://proxy.local:3128");
}

void secrets_never_emitted() {
    ConfigPlan p = convert_python_config_text(R"JSON({
      "proxy_url": "http://user:proxypassword@proxy.example.com:8080",
      "site_logins": [
        {"url": "https://a.example", "user": "bob", "blob": "BLOBONE",
         "password": "PWONE"},
        {"url": "https://b.example", "user": "carol", "token": "TOKENTWO"}
      ]
    })JSON");
    assert(p.ok);
    std::string all = all_strings(p);
    assert(setting(p, "proxy_url") == "http://proxy.example.com:8080");
    assert(count_warnings(p.warnings, WarningKind::dropped_secret) >= 4);
    for (const char* secret : {"proxypassword", "BLOBONE", "PWONE", "TOKENTWO",
                               "user:proxypassword"})
        assert(!contains(all, secret));
    assert(setting(p, "site_logins") ==
           R"JSON([{"url":"https://a.example","user":"bob"},{"url":"https://b.example","user":"carol"}])JSON");
}

void unknown_keys_and_defaults() {
    ConfigPlan p = convert_python_config_text(R"JSON({
      "future_setting": {"nested": [1, 2]}, "experimental_flag": true,
      "schema_version": 2
    })JSON");
    assert(p.ok);
    assert(p.preserved_unknown.count("future_setting") == 1 &&
           p.preserved_unknown["future_setting"] == R"JSON({"nested":[1,2]})JSON");
    assert(p.preserved_unknown.count("experimental_flag") == 1 &&
           p.preserved_unknown["experimental_flag"] == "true");
    assert(p.preserved_unknown.count("schema_version") == 1);
    assert(has(p, WarningKind::unknown_key_preserved, "future_setting"));
    assert(has(p, WarningKind::unsupported_value, "schema_version"));

    // Defaults parity: {} yields app/config_store.py DEFAULTS equivalents.
    ConfigPlan d = convert_python_config_text("{}");
    assert(d.ok);
    assert(setting(d, "threads") == "8");
    assert(setting(d, "max_concurrent") == "3");
    assert(setting(d, "port") == "20260");
    assert(setting(d, "global_speed") == "0");
    assert(setting(d, "speed_limiter_on") == "0");
    assert(setting(d, "theme") == "dark");
    assert(setting(d, "show_completion_notifications") == "1");
    assert(setting(d, "show_file_info") == "1");
    assert(setting(d, "show_queue_panel") == "0");
    assert(setting(d, "progress_view") == "normal");
    assert(setting(d, "clipboard_monitor") == "1");
    assert(setting(d, "launch_on_startup") == "0");
    assert(setting(d, "force_key") == "ctrl");
    assert(setting(d, "prevent_key") == "alt");
    assert(setting(d, "remember_category") == "1");
    assert(setting(d, "server_file_date") == "0");
    assert(setting(d, "ignore_last_modified") == "0");
    assert(setting(d, "host_threads") == "{}");
    assert(setting(d, "sounds") == "{}");
    assert(setting(d, "site_logins") == "[]");
    assert(setting(d, "sort_column") == "added");
    assert(setting(d, "sort_ascending") == "1");
    assert(setting(d, "column_order") ==
           R"JSON(["name","size","status","eta","rate","date","desc"])JSON");
    assert(setting(d, "toolbar_scale") == "1");
    assert(setting(d, "toolbar_buttons") == "[]");
    assert(setting(d, "window_geometry") == "");
    assert(d.settings.count("window_rect") == 0);
    assert(setting(d, "selected_queue") == "Default");
    assert(setting(d, "double_click_action") == "properties");
    assert(setting(d, "update_channel") == "beta");
    assert(setting(d, "auto_check_updates") == "0");
    assert(d.queues.size() == 1 && d.queues[0].name == "Default" &&
           d.queues[0].max_active == 3 && !d.queues[0].running);
}

PythonDownloadRow base_row() {
    return {
        {"id", "job-1"},
        {"url", "https://files.example.com/movie.mp4"},
        {"effective_url", "https://cdn.example.com/movie.mp4?tok=1"},
        {"source_url", "https://page.example.com/watch"},
        {"filename", "movie.mp4"},
        {"dest_dir", "C:\\Users\\Test\\Downloads"},
        {"temp_path", "C:\\tmp\\movie.mp4.part"},
        {"chunk_dir", "C:\\tmp\\chunks1"},
        {"description", "A movie"},
        {"category", "Video"},
        {"queue_name", "Night"},
        {"queue_position", "3"},
        {"status", "downloading"},
        {"total_size", "1000000"},
        {"supports_ranges", "1"},
        {"etag", "\"strong123\""},
        {"last_modified", "Wed, 21 Oct 2015 07:28:00 GMT"},
        {"headers_json",
         "{\"User-Agent\":\"UA/1.0\",\"Authorization\":\"Bearer AUTHSECRET\","
         "\"Cookie\":\"session=COOKIESCRET\",\"X-Custom\":\"dropme\"}"},
        {"max_connections", "12"},
        {"bytes_downloaded", "400000"},
        {"error_message", ""},
        {"capture_id", "cap-1"},
        {"created_at", "1700000000"},
        {"updated_at", "1700000100"},
        {"retry_count", "2"},
        {"next_retry_at", "1700000200"},
    };
}

void status_and_resume_rules() {
    // Even a strong ETag cannot prove the Python chunks form a prefix.
    std::vector<MigrationWarning> w;
    PlannedDownload r = plan_download_row(base_row(), w);
    assert(!r.rejected && !r.duplicate);
    const DownloadInsertPlan& p = r.plan;
    assert(p.status == "paused");
    assert(p.url == "https://cdn.example.com/movie.mp4?tok=1");
    assert(p.path == "C:\\Users\\Test\\Downloads\\movie.mp4");
    assert(p.size == 1000000 && p.done == 0);
    assert(p.validator == "Wed, 21 Oct 2015 07:28:00 GMT");  // date is the identity
    assert(p.identity_key == "capture:cap-1");
    assert(p.queue == "Night" && p.has_queue_position &&
           p.queue_position == 3);
    assert(p.threads == 12 && p.retry_count == 2 &&
           p.next_retry_at == 1700000200.0);
    assert(p.segment_plan == SegmentPlanKind::reset_single_partial);
    assert(has(w, WarningKind::status_mapped, "status"));
    assert(has(w, WarningKind::segments_reset, "segments"));
    assert(has(w, WarningKind::partial_unverified, "bytes_downloaded"));
    // Secrets: Authorization value nowhere; cookie only in dedicated field
    // (and therefore in the native replay headers built from it).
    assert(p.cookies == "session=COOKIESCRET");
    assert(contains(p.headers, "User-Agent: UA/1.0"));
    assert(contains(p.headers, "Cookie: session=COOKIESCRET"));
    assert(!contains(p.headers, "AUTHSECRET") &&
           !contains(p.cookies, "AUTHSECRET") &&
           !contains(p.validator, "AUTHSECRET"));
    assert(has(w, WarningKind::dropped_secret, "authorization"));

    // queued/probing also never auto-resume; completed detaches queue.
    for (const char* status : {"queued", "probing"}) {
        PythonDownloadRow row = base_row();
        row["status"] = status;
        std::vector<MigrationWarning> ww;
        PlannedDownload q = plan_download_row(row, ww);
        assert(!q.rejected && q.plan.status == "paused");
        assert(has(ww, WarningKind::status_mapped, "status"));
    }
    {
        PythonDownloadRow row = base_row();
        row["status"] = "completed";
        row["bytes_downloaded"] = "1000000";
        std::vector<MigrationWarning> ww;
        PlannedDownload q = plan_download_row(row, ww);
        assert(q.plan.status == "completed" && !q.plan.has_queue_position);
        assert(q.plan.done == q.plan.size);
    }
    {
        // No usable validator -> done reset (weak ETag is not usable, but a
        // valid HTTP date is: validator falls back to the date here).
        PythonDownloadRow row = base_row();
        row["etag"] = "W/\"weak\"";
        row["last_modified"] = "not-a-date";
        std::vector<MigrationWarning> ww;
        PlannedDownload q = plan_download_row(row, ww);
        assert(q.plan.validator.empty() && q.plan.done == 0);
        assert(has(ww, WarningKind::validator_missing, "bytes_downloaded"));
    }
    {
        // done > size is inconsistent -> reset.
        PythonDownloadRow row = base_row();
        row["bytes_downloaded"] = "2000000";
        std::vector<MigrationWarning> ww;
        PlannedDownload q = plan_download_row(row, ww);
        assert(q.plan.done == 0);
    }
    {
        // Unknown size -> done cannot be trusted.
        PythonDownloadRow row = base_row();
        row.erase("total_size");
        std::vector<MigrationWarning> ww;
        PlannedDownload q = plan_download_row(row, ww);
        assert(q.plan.size == 0 && q.plan.done == 0);
    }
}

void malformed_downloads() {
    auto expect_reject = [](PythonDownloadRow row) {
        std::vector<MigrationWarning> w;
        PlannedDownload r = plan_download_row(row, w);
        assert(r.rejected);
        assert(has(w, WarningKind::row_rejected));
    };
    { PythonDownloadRow row = base_row(); row["url"] = "";
      row["effective_url"] = ""; expect_reject(row); }
    { PythonDownloadRow row = base_row(); row["filename"] = "..";
      expect_reject(row); }
    { PythonDownloadRow row = base_row(); row.erase("dest_dir");
      row.erase("final_path"); expect_reject(row); }
    { PythonDownloadRow row = base_row(); row.erase("id");
      row.erase("capture_id"); expect_reject(row); }
    { PythonDownloadRow row = base_row();
      row["url"] = "ftp://files.example.com/x.bin";
      row["effective_url"] = "ftp://files.example.com/x.bin";
      expect_reject(row); }
    // Malformed config inputs are rejected safely, never half-applied.
    assert(!convert_python_config_text("{not json").ok);
    assert(!convert_python_config_text("[1,2,3]").ok);
    assert(!convert_python_config_text("\"text\"").ok);
    ConfigPlan bad = convert_python_config_text("{not json");
    assert(bad.settings.empty() && bad.queues.empty());
    assert(has(bad.warnings, WarningKind::malformed_input));
}

void apply_idempotency_and_dry_run() {
    ConfigPlan config = convert_python_config_text(full_config());
    assert(config.ok);
    PythonDownloadRow row = base_row();
    DownloadsPlan batch = plan_download_rows({row});
    assert(batch.insert_count == 1 && batch.duplicate_count == 0);

    // Dry run: counts describe the would-be apply; sink is untouched.
    NativeSinkModel sink;
    const NativeSinkModel before = sink;
    MigrationReport dry = apply_migration_plan(sink, config, batch, true);
    assert(sink == before);
    assert(dry.dry_run && dry.downloads_inserted == 1 &&
           dry.queues_inserted == 2 && dry.settings_written > 0);

    // Real apply, then apply again: second pass is all skipped/unchanged.
    MigrationReport first = apply_migration_plan(sink, config, batch, false);
    assert(first.downloads_inserted == 1 && first.queues_inserted == 2);
    const NativeSinkModel after_first = sink;
    MigrationReport second = apply_migration_plan(sink, config, batch, false);
    assert(second.downloads_inserted == 0);
    assert(second.downloads_skipped_duplicate == 1);
    assert(second.queues_inserted == 0 &&
           second.queues_skipped_existing == 2);
    assert(second.settings_written == 0 &&
           second.settings_unchanged == first.settings_written);
    assert(sink == after_first);

    // Batch duplicates and pre-existing identities are skipped at plan time.
    PythonDownloadRow other = base_row();
    other["id"] = "job-2";  // same capture_id + same path as base_row
    DownloadsPlan dup = plan_download_rows({row, other});
    assert(dup.insert_count == 1 && dup.duplicate_count == 1);
    DownloadsPlan existing = plan_download_rows(
        {row}, {"capture:cap-1"}, {});
    assert(existing.insert_count == 0 && existing.duplicate_count == 1);
    DownloadsPlan existing_path = plan_download_rows(
        {row}, {}, {"C:\\Users\\Test\\Downloads\\movie.mp4"});
    assert(existing_path.insert_count == 0 &&
           existing_path.duplicate_count == 1);

    // Rows are ordered by created_at so native ids preserve Python order.
    PythonDownloadRow late = base_row();
    late["id"] = "job-late"; late["capture_id"] = "cap-late";
    late["filename"] = "late.bin";
    late["created_at"] = "1700000999";
    PythonDownloadRow early = base_row();
    early["id"] = "job-early"; early["capture_id"] = "cap-early";
    early["filename"] = "early.bin";
    early["created_at"] = "1600000000";
    DownloadsPlan ordered = plan_download_rows({late, early});
    assert(ordered.rows.size() == 2 &&
           ordered.rows[0].plan.source_id == "job-early" &&
           ordered.rows[1].plan.source_id == "job-late");
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "full") full_config_golden();
    else if (name == "categories") categories_golden();
    else if (name == "clamps") clamps_and_enums();
    else if (name == "secrets") secrets_never_emitted();
    else if (name == "defaults") unknown_keys_and_defaults();
    else if (name == "status") status_and_resume_rules();
    else if (name == "malformed") malformed_downloads();
    else if (name == "apply") apply_idempotency_and_dry_run();
    else return 2;
    std::cout << "ok\n";
}
"""


class NativePythonMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-python-migration-")
        source = pathlib.Path(cls.temp.name) / "python_migration_fixture.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "python_migration_fixture.exe"
        try:
            run = subprocess.run(
                # http_parity.h (included by python_migration.h) needs
                # C++20 chrono, matching native/build.ps1 (-std=c++20).
                [zig, "c++", "-std=c++20", "-O0", "-I",
                 str(ROOT / "native"), str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360,
                cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def check(self, scenario):
        run = subprocess.run(
            [str(self.exe), scenario], capture_output=True, text=True,
            timeout=15, cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_full_config_golden(self):
        self.check("full")

    def test_categories_dict_to_array_golden(self):
        self.check("categories")

    def test_clamps_and_enum_repairs(self):
        self.check("clamps")

    def test_secrets_never_emitted(self):
        self.check("secrets")

    def test_unknown_keys_preserved_and_defaults_parity(self):
        self.check("defaults")

    def test_status_mapping_and_resume_rules(self):
        self.check("status")

    def test_malformed_inputs_rejected_safely(self):
        self.check("malformed")

    def test_idempotent_apply_and_dry_run_purity(self):
        self.check("apply")

    def test_header_covers_python_defaults_and_columns(self):
        header = (ROOT / "native" / "python_migration.h").read_text(
            encoding="utf-8")
        for key in PYTHON_DEFAULTS:
            self.assertIn(f'"{key}"', header, key)
        for column in sorted(JOB_COLUMNS | {"id"}):
            self.assertIn(f'"{column}"', header, column)

    def test_header_is_pure_and_reuses_parity_helpers(self):
        text = (ROOT / "native" / "python_migration.h").read_text(
            encoding="utf-8")
        self.assertIn('#include "json.h"', text)
        self.assertIn('#include "category_parity.h"', text)
        self.assertIn('#include "capture_parity.h"', text)
        self.assertIn('#include "http_parity.h"', text)
        lowered = text.lower()
        for banned in ("#include <windows", "#include <winhttp",
                       "#include <winsock", "#include <sqlite"):
            self.assertNotIn(banned, lowered)


if __name__ == "__main__":
    unittest.main()
