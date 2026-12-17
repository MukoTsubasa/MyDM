"""Isolated C++ tests for native/grabber_projects.h; no Win32, no SQLite.

Compiles the header with the same Zig C++17 harness style as
test_native_queue_persistence.py. Scenarios mirror the live Python:
GrabberDialog (app/dialogs.py:1586-1800), project persistence
(core/state.py:237-292 via core/downloader.py:1677-1689) and the scanner
policy in core/grabber.py.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "grabber_projects.h"
#include <cassert>
#include <iostream>
#include <string>
#include <vector>

using namespace grabber_projects;

GrabberFile file(const std::string& url, const std::string& title = "",
                 const std::string& source = "https://site.test/index.html") {
    GrabberFile item = make_discovered_file(url, title, source);
    item.category = category_for(item.url, item.title);
    return item;
}

GrabberProject sample_project(const std::string& name = "Images") {
    GrabberProject project;
    project.name = name;
    project.settings.url = "https://site.test/index.html";
    project.settings.max_files = 12;
    project.settings.depth = 1;
    project.settings.allowed_extensions = "zip png";
    GrabberFile a = file("https://cdn.test/a.zip");
    a.selected = true;
    GrabberFile b = file("https://site.test/b.PDF?sig=1", "Annual report");
    b.ext = "pdf";
    project.files = {a, b};
    project.visited = {"https://site.test/index.html"};
    project.status = "idle";
    project.created_at = 1700000000.0;
    project.updated_at = 1700003600.0;
    return project;
}

void roundtrip() {
    GrabberProject project = sample_project();
    std::string json = serialize_project_json(project);
    // Exact Python row-dict shape (state.py _grabber_project, dialogs _settings).
    assert(json.find("\"name\":\"Images\"") != std::string::npos);
    assert(json.find("\"settings\":{\"url\":\"https://site.test/index.html\","
                     "\"max_files\":12,\"depth\":1,"
                     "\"allowed_extensions\":\"zip png\"}") !=
           std::string::npos);
    assert(json.find("\"files\":[{\"url\":\"https://cdn.test/a.zip\","
                     "\"title\":\"\",\"ext\":\"zip\","
                     "\"source_page\":\"https://site.test/index.html\","
                     "\"category\":\"Compressed\",\"selected\":true,"
                     "\"status\":\"discovered\"}") != std::string::npos);
    assert(json.find("\"visited\":[\"https://site.test/index.html\"]") !=
           std::string::npos);
    assert(json.find("\"status\":\"idle\"") != std::string::npos);
    assert(json.find("\"created_at\":1700000000") != std::string::npos);
    GrabberProject parsed;
    std::string error;
    assert(parse_project_json(json, parsed, error));
    assert(parsed == project);
    // Serializing the parsed copy is a fixed point.
    assert(serialize_project_json(parsed) == json);
    // Blob (settings value) round-trip over several projects.
    ProjectList store;
    GrabberProject other = sample_project("Docs");
    store.push_back(project);
    store.push_back(other);
    ProjectList decoded;
    assert(decode_projects_blob(encode_projects_blob(store), decoded, error));
    assert(decoded == store);
    // Empty blob text = empty store.
    assert(decode_projects_blob("", decoded, error) && decoded.empty());
    assert(decode_projects_blob("[]", decoded, error) && decoded.empty());
    // Defaults for absent optional fields (legacy/hand-written rows).
    GrabberProject minimal;
    assert(parse_project_json(
        "{\"name\":\"M\",\"files\":[{\"url\":\"https://x.test/f.png\"}]}",
        minimal, error));
    assert(minimal.settings.max_files == 200 && minimal.settings.depth == 0);
    assert(minimal.files[0].ext == "png");
    assert(minimal.files[0].category == "General");
    assert(minimal.files[0].selected == false);
    assert(minimal.files[0].status == "discovered");
    assert(minimal.status == "idle");
}

void malformed() {
    GrabberProject project;
    std::string error;
    auto rejects = [&](const std::string& text) {
        GrabberProject out;
        return !parse_project_json(text, out, error) && !error.empty();
    };
    assert(rejects("{not json"));
    assert(rejects(""));
    assert(rejects("[1,2]"));                       // root not an object
    assert(rejects("{\"settings\":{}}"));           // missing name
    assert(rejects("{\"name\":7}"));                // name not a string
    assert(rejects("{\"name\":\"A\",\"settings\":[]}"));
    assert(rejects("{\"name\":\"A\",\"settings\":{\"depth\":\"deep\"}}"));
    assert(rejects("{\"name\":\"A\",\"settings\":{\"max_files\":1.5}}"));
    assert(rejects("{\"name\":\"A\",\"files\":{}}"));
    assert(rejects("{\"name\":\"A\",\"files\":[{\"title\":\"x\"}]}")); // no url
    assert(rejects("{\"name\":\"A\",\"files\":[{\"url\":3}]}"));
    assert(rejects("{\"name\":\"A\",\"files\":[{\"url\":\"u\",\"selected\":\"yes\"}]}"));
    assert(rejects("{\"name\":\"A\",\"visited\":[\"ok\",42]}"));
    assert(rejects("{\"name\":\"A\"} trailing"));
    // Blob-level rejections.
    ProjectList store;
    assert(!decode_projects_blob("{}", store, error));            // not array
    assert(!decode_projects_blob("[{\"name\":\"A\"},{\"name\":\"A\"}]",
                                 store, error));                  // dup name
    assert(!decode_projects_blob("[{\"name\":\"A\"},]", store, error));
    // A failed decode leaves the caller's list untouched.
    store.push_back(sample_project());
    assert(!decode_projects_blob("garbage", store, error));
    assert(store.size() == 1);
}

void store_ops() {
    ProjectList store;
    std::string error;
    // Python save rejects an empty (after strip) name: state.py:266-268.
    GrabberProject blank = sample_project("   ");
    assert(!save_project(store, blank, 100.0, error));
    assert(error == kEnterProjectNameError);
    assert(store.empty());
    // Name is stripped on save (state.py:266).
    GrabberProject images = sample_project("  Images  ");
    images.created_at = 0;
    images.updated_at = 0;
    assert(save_project(store, images, 1000.0, error));
    assert(store.size() == 1 && store[0].name == "Images");
    assert(store[0].created_at == 1000.0 && store[0].updated_at == 1000.0);
    assert(store[0].status == "idle");
    GrabberProject docs = sample_project("Docs");
    docs.files.clear();
    assert(save_project(store, docs, 2000.0, error));
    assert(find_project(store, "Docs") != nullptr);
    // Replace by name: content replaced, created_at kept, updated_at bumped
    // (state.py ON CONFLICT keeps created_at:274-277).
    GrabberProject replacement = sample_project("Images");
    replacement.files.resize(1);
    assert(save_project(store, replacement, 3000.0, error));
    assert(store.size() == 2);
    const GrabberProject* kept = find_project(store, "Images");
    assert(kept && kept->files.size() == 1);
    assert(kept->created_at == 1000.0 && kept->updated_at == 3000.0);
    // Status: empty defaults to "idle" (state.py:279 str(status or "idle")).
    GrabberProject weird = sample_project("Weird");
    weird.status = "";
    assert(save_project(store, weird, 4000.0, error));
    assert(find_project(store, "Weird")->status == "idle");
    // get/delete use the name EXACTLY, no strip (state.py:250,290).
    assert(find_project(store, " Images") == nullptr);
    assert(!delete_project(store, " Images "));
    assert(delete_project(store, "Docs"));
    assert(find_project(store, "Docs") == nullptr);
    assert(!delete_project(store, "Docs"));
    // List summaries: updated_at DESC, file count + created carried along.
    std::vector<ProjectSummary> summaries = list_project_summaries(store);
    assert(summaries.size() == 2);
    assert(summaries[0].name == "Weird" && summaries[0].updated_at == 4000.0);
    // Weird kept the created_at carried in the saved project (only a
    // zero created_at is stamped with `now`); updated_at is `now`.
    assert(summaries[0].created_at == 1700000000.0 &&
           summaries[0].file_count == 2);
    assert(summaries[1].name == "Images" && summaries[1].file_count == 1);
    assert(summaries[1].created_at == 1000.0);
    // Callback persistence round-trip (what main.cpp backs with settings).
    static std::string blob;
    ProjectStoreCallbacks callbacks;
    callbacks.load_blob = [] { return blob; };
    callbacks.save_blob = [](const std::string& text) { blob = text; return true; };
    blob.clear();
    ProjectList loaded;
    assert(load_projects(callbacks, loaded, error) && loaded.empty());
    assert(persist_projects(store, callbacks, error));
    assert(load_projects(callbacks, loaded, error));
    assert(loaded == store);
}

void clamps_and_ui_parse() {
    // Depth clamp 0..2 (grabber.py:158, dialogs spinbox 0..2 at :1627).
    assert(clamp_depth(-3) == 0 && clamp_depth(0) == 0);
    assert(clamp_depth(2) == 2 && clamp_depth(9) == 2);
    // Max files (grabber.py:159): 0/missing -> 200, negative -> 1, cap 5000.
    assert(normalize_max_files(0) == 200);
    assert(normalize_max_files(-5) == 1);
    assert(normalize_max_files(1) == 1);
    assert(normalize_max_files(200) == 200);
    assert(normalize_max_files(5000) == 5000);
    assert(normalize_max_files(999999) == 5000);
    // _settings() (dialogs.py:1668-1674): empty text -> defaults, raw ints kept.
    GrabberSettings settings;
    std::string error;
    assert(parse_settings_ui("  https://site.test/ ", "", "", "zip",
                             settings, error));
    assert(settings.url == "https://site.test/");
    assert(settings.depth == 0 && settings.max_files == 200);
    assert(parse_settings_ui("https://site.test/", "-1", "0", "",
                             settings, error));
    assert(settings.depth == -1 && settings.max_files == 0); // raw; plan clamps
    ScanPlan plan = make_scan_plan(settings);
    assert(plan.depth == 0 && plan.max_files == 200);
    assert(parse_settings_ui("https://site.test/", "9", "99999", "",
                             settings, error));
    plan = make_scan_plan(settings);
    assert(plan.depth == 2 && plan.max_files == 5000);
    // Non-numeric depth/limit -> the exact dialogs.py:1719 error.
    assert(!parse_settings_ui("https://site.test/", "deep", "10", "",
                              settings, error));
    assert(error == kNumbersError);
    assert(!parse_settings_ui("https://site.test/", "1", "1.5", "",
                              settings, error));
    assert(error == kNumbersError);
    assert(!parse_settings_ui("https://site.test/", "1", "10 files", "",
                              settings, error));
    // Start-page gate (dialogs.py:1713): literal http(s) prefix.
    assert(has_http_prefix("https://site.test/"));
    assert(has_http_prefix(" http://site.test "));
    assert(!has_http_prefix("HTTP://site.test"));
    assert(!has_http_prefix("ftp://site.test"));
    assert(!has_http_prefix("site.test"));
    // Allowed-extension parsing (grabber.py:160-161).
    std::set<std::string> allowed = parse_allowed_extensions(".ZIP, png  .Pdf");
    assert(allowed.size() == 3 && allowed.count("zip") && allowed.count("png") &&
           allowed.count("pdf"));
    assert(parse_allowed_extensions("").empty());
    assert(extension_filtered("zip", allowed) == false);
    assert(extension_filtered("exe", allowed) == true);
    assert(extension_filtered("", allowed) == false); // grabber.py:186
    // Level gate + same-site child enqueue (grabber.py:198-203).
    assert(can_follow_links(0, 1) && !can_follow_links(1, 1));
    assert(can_follow_links(1, 2) && !can_follow_links(2, 2));
    assert(same_site_as("https://site.test/a.html", "https://site.test/"));
    assert(!same_site_as("https://cdn.test/a.html", "https://site.test/"));
    assert(same_site_as("https://cdn.test/a.html", "relative-start"));
    // 120s limit is strict (grabber.py:172 `>`).
    assert(!scan_time_limit_reached(120.0));
    assert(scan_time_limit_reached(120.1));
}

void classification_and_categories() {
    // Extension + page/file split (grabber.py:31 PAGE_EXT, :65-73).
    assert(url_extension("https://x.test/A.MP4?sig=1#frag") == "mp4");
    assert(url_extension("https://x.test/dir/") == "");
    assert(url_extension("https://x.test/.hidden") == "hidden");
    assert(is_page_url("https://x.test/about.html"));
    assert(is_page_url("https://x.test/search.php?q=1"));
    assert(is_page_url("https://x.test/path"));         // empty ext = page
    assert(!is_page_url("https://x.test/movie.mp4"));
    assert(!is_page_url("https://x.test/archive.zip"));
    assert(!is_page_url("https://x.test/page.html5"));
    // Public-http gate (grabber.py:40-45).
    assert(is_public_http_url("https://site.test/f.zip"));
    assert(is_public_http_url("http://user@site.test:8080/f.zip"));
    assert(!is_public_http_url("https://localhost/f.zip"));
    assert(!is_public_http_url("https://127.0.0.1/f.zip"));
    assert(!is_public_http_url("http://[::1]/f.zip"));
    assert(!is_public_http_url("ftp://site.test/f.zip"));
    assert(!is_public_http_url("/relative/f.zip"));
    // category_for buckets (grabber.py:118-133), one per Python group.
    assert(category_for("https://x.test/song.mp3") == "Music");
    assert(category_for("https://x.test/song.wma") == "Music");
    assert(category_for("https://x.test/song.wav") == "General"); // differs from router
    assert(category_for("https://x.test/clip.MP4") == "Video");
    assert(category_for("https://x.test/clip.mpeg") == "Video");
    assert(category_for("https://x.test/clip.mpd") == "Video");
    assert(category_for("https://x.test/pack.7z") == "Compressed");
    assert(category_for("https://x.test/pack.iso") == "Compressed");
    assert(category_for("https://x.test/pack.zst") == "General"); // not in grabber set
    assert(category_for("https://x.test/setup.appx") == "Programs");
    assert(category_for("https://x.test/setup.dmg") == "General"); // not in grabber set
    assert(category_for("https://x.test/report.pdf") == "Documents");
    assert(category_for("https://x.test/notes.odt") == "General"); // not in grabber set
    assert(category_for("https://x.test/pic.webp") == "Images");
    assert(category_for("https://x.test/blob.bin") == "General");
    assert(category_for("https://x.test/noext") == "General");
    // Explicit filename argument wins over the URL (grabber.py:120).
    assert(category_for("https://x.test/download", "manual.mp3") == "Music");
    // Scanner quirk (grabber.py:191): the TITLE is passed as filename, so a
    // titled mp3 is "General" unless the title itself carries an extension.
    assert(category_for("https://x.test/song.mp3", "My Song") == "General");
    assert(category_for("https://x.test/song.mp3", "My Song.mp3") == "Music");
    assert(category_for("https://x.test/song.mp3", "") == "Music");
    // Grabber category -> native folder name (General = download root).
    assert(category_folder_name_for_grabber_category("Compressed") == "Compressed");
    assert(category_folder_name_for_grabber_category("General") == "");
    assert(category_folder_name_for_grabber_category("Bogus") == "");
    // Discovered item shape (grabber.py:76-80): title truncated to 200.
    GrabberFile item = make_discovered_file(
        "https://x.test/a.zip", std::string(250, 't'), "https://x.test/");
    assert(item.title.size() == 200 && item.status == "discovered");
    assert(item.selected == false && item.ext == "zip");
    // Row display (dialogs.py:1686-1692).
    GrabberFileRow row = display_row(
        file("https://x.test/dir/report.pdf?x=1", "", "https://x.test/p.html"));
    assert(row.name == "report.pdf?x=1"); // Python rsplit("/",1) keeps the query
    assert(row.type == "PDF" && row.category == "Documents");
    assert(row.source == "https://x.test/p.html" && row.use_glyph.empty());
    GrabberFile noext = file("https://x.test/blob");
    assert(display_row(noext).type == "FILE");
    GrabberFile titled = file("https://x.test/a.zip", "Pack");
    titled.selected = true;
    GrabberFileRow trow = display_row(titled);
    assert(trow.name == "Pack" && trow.use_glyph == "\xE2\x9C\x93");
    assert(url_basename("https://x.test/a.zip?sig=1#f") == "a.zip");
}

void selection_and_stop() {
    std::vector<GrabberFile> found;
    found.push_back(file("https://x.test/a.zip", "A"));
    found.push_back(file("https://x.test/b.mp3"));
    found.push_back(file("https://x.test/c.pdf", "Doc"));
    // New scan results start unchecked (grabber.py:78 selected False).
    assert(count_selected(found) == 0);
    // Toggle single (dialogs.py:1694-1704); out-of-range is a no-op.
    assert(toggle_selected(found, 1) && found[1].selected);
    assert(toggle_selected(found, 1) && !found[1].selected);
    assert(!toggle_selected(found, 99));
    assert(!set_selected(found, 99, true));
    // Check/uncheck all (dialogs.py:1706-1709).
    check_all(found, true);
    assert(count_selected(found) == 3);
    check_all(found, false);
    assert(count_selected(found) == 0);
    assert(set_selected(found, 2, true) && set_selected(found, 0, true));
    // Strict selection keeps scan order...
    std::vector<GrabberFile> picked = selected_files(found);
    assert(picked.size() == 2 && picked[0].url == "https://x.test/a.zip" &&
           picked[1].url == "https://x.test/c.pdf");
    // ...but _ok falls back to ALL files when nothing is checked
    // (dialogs.py:1780 `[item for item in self.found if item.get("selected")]
    //  or list(self.found)`).
    check_all(found, false);
    assert(selected_files(found).empty());
    assert(files_for_add(found).size() == 3);
    set_selected(found, 1, true);
    assert(files_for_add(found).size() == 1);
    // Download candidates carry url + filename inputs for main.cpp rows.
    std::vector<DownloadCandidate> candidates = candidates_for_add(found);
    assert(candidates.size() == 1);
    assert(candidates[0].url == "https://x.test/b.mp3");
    assert(candidates[0].filename == "b.mp3");
    assert(candidates[0].ext == "mp3");
    // b.mp3 has no title -> category_for(url, "") = Music.
    assert(candidates[0].category == "Music");
    assert(candidates[0].selected);
    check_all(found, false);
    candidates = candidates_for_add(found);
    assert(candidates.size() == 3 && !candidates[2].selected);
    assert(candidates[2].filename == "c.pdf");

    // --- Stop/cancel + duplicate suppression + caps (grabber.py:149-206)
    GrabberSettings settings;
    settings.url = "https://site.test/";
    settings.depth = 1;
    settings.max_files = 2;
    ScanAccumulator scan(make_scan_plan(settings));
    assert(scan.begin_page("https://site.test/", 0.0) == PageBegin::proceed);
    assert(scan.begin_page("https://site.test/", 1.0) ==
           PageBegin::duplicate_or_limit); // seen page suppressed
    assert(scan.accept_discovered("https://site.test/a.zip", "A",
                                  "https://site.test/") == FileAccept::added);
    // Scanner category quirk: title "A" has no extension -> General.
    assert(scan.files()[0].category == "General");
    assert(scan.accept_discovered("https://site.test/a.zip", "",
                                  "https://site.test/") == FileAccept::duplicate);
    assert(scan.accept_discovered("https://site.test/b.zip", "",
                                  "https://site.test/") == FileAccept::added);
    assert(scan.limit_reached()); // max_files=2 reached -> caller breaks
    assert(scan.accept_discovered("https://site.test/c.zip", "",
                                  "https://site.test/") ==
           FileAccept::limit_reached);
    assert(scan.files().size() == 2 && scan.visited().size() == 1);
    // Child enqueue: same site + below depth + unseen only.
    assert(scan.should_enqueue_child("https://site.test/p2.html", 0));
    assert(!scan.should_enqueue_child("https://other.test/p2.html", 0));
    assert(!scan.should_enqueue_child("https://site.test/p3.html", 1));
    assert(!scan.should_enqueue_child("https://site.test/", 0));
    // Cancel token stops both page and file acceptance (grabber.py:168).
    scan.cancel();
    assert(scan.is_cancelled() && scan.should_stop());
    assert(scan.begin_page("https://site.test/p9.html", 0.0) ==
           PageBegin::cancelled);
    assert(scan.accept_discovered("https://site.test/d.zip", "",
                                  "https://site.test/") == FileAccept::cancelled);
    // Time limit + page cap + allowed-extension filter.
    GrabberSettings filtered;
    filtered.url = "https://site.test/";
    filtered.allowed_extensions = "zip";
    ScanAccumulator scan2(make_scan_plan(filtered));
    assert(scan2.begin_page("https://site.test/", 121.0) ==
           PageBegin::time_limit_reached);
    assert(scan2.begin_page("https://site.test/", 0.0) == PageBegin::proceed);
    assert(scan2.accept_discovered("https://site.test/a.exe", "",
                                   "https://site.test/") == FileAccept::filtered);
    assert(scan2.accept_discovered("https://site.test/a.zip", "",
                                   "https://site.test/") == FileAccept::added);
    GrabberSettings many;
    many.url = "https://site.test/";
    ScanAccumulator scan3(make_scan_plan(many));
    for (int i = 0; i < 200; ++i)
        assert(scan3.begin_page("https://site.test/p" + std::to_string(i),
                                0.0) == PageBegin::proceed);
    assert(scan3.begin_page("https://site.test/p200", 0.0) ==
           PageBegin::duplicate_or_limit);
    assert(scan3.visited().size() == 200);
}

void progress_text() {
    // Exact strings from app/dialogs.py (1634,1680-1681,1724,1740,1742,
    // 1747-1748,1764,1772) and core/grabber.py:173.
    assert(progress_no_scan() == "No scan yet.");
    assert(progress_scanning_start() == "Scanning\xE2\x80\xA6");
    assert(progress_found_files(0) == "Found 0 file(s)\xE2\x80\xA6");
    assert(progress_found_files(7) == "Found 7 file(s)\xE2\x80\xA6");
    assert(progress_scanning_page("https://site.test/index.html") ==
           "Scanning https://site.test/index.html");
    assert(progress_done(3, 2) == "Found 3 file(s) on 2 page(s).");
    assert(progress_done(0, 1) == "Found 0 file(s) on 1 page(s).");
    assert(progress_stopping() == "Stopping\xE2\x80\xA6");
    assert(progress_loaded("Images", 2) ==
           "Loaded 2 file(s) from project \xE2\x80\x9CImages\xE2\x80\x9D.");
    assert(progress_project_saved("Images") ==
           "Project \xE2\x80\x9CImages\xE2\x80\x9D saved.");
    assert(std::string(kScanTimeLimitText) == "Scan time limit reached.");
    assert(std::string(kEnterUrlError) == "Enter a http(s) page URL.");
    assert(std::string(kNumbersError) ==
           "Page levels and maximum files must be numbers.");
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "roundtrip") roundtrip();
    else if (name == "malformed") malformed();
    else if (name == "store_ops") store_ops();
    else if (name == "clamps") clamps_and_ui_parse();
    else if (name == "categories") classification_and_categories();
    else if (name == "selection_stop") selection_and_stop();
    else if (name == "progress") progress_text();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeGrabberProjectsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-grabber-projects-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "grabber_projects.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "grabber_projects.exe"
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

    def test_project_json_roundtrip(self):
        self.check("roundtrip")

    def test_malformed_project_json_rejected(self):
        self.check("malformed")

    def test_project_store_save_replace_delete_list(self):
        self.check("store_ops")

    def test_depth_maxfiles_clamps_and_ui_parse(self):
        self.check("clamps")

    def test_classification_and_category_buckets(self):
        self.check("categories")

    def test_selection_model_and_stop_behavior(self):
        self.check("selection_stop")

    def test_progress_text_matches_python(self):
        self.check("progress")


if __name__ == "__main__":
    unittest.main()
