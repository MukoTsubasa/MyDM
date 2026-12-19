"""Native Python-dict -> array category migration (native/category_parity.h).

Policy-only C++ harness compiled with zig, mirroring
tests/test_native_ui_parity.py. Expected shapes/defaults are tied to the
live Python code: core/categories.py DEFAULT_RULES,
app/main.py _apply_categories (dict overlay + safe_folder), and
app/dialogs.py CategoryDialog ({name, extensions, folder} strings).
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# The Python reference implementation now lives under old-python-build/.
sys.path.insert(0, str(ROOT / "old-python-build"))
from core.categories import DEFAULT_RULES  # noqa: E402

HARNESS = r"""
#include "category_parity.h"
#include <cassert>
#include <iostream>
#include <string>
#include <vector>
using namespace category_parity;
using namespace ui_parity;

namespace {

const NormalizedCategory* find_cat(const CategoryConversion& c,
                                   const char* name) {
    for (const NormalizedCategory& rule : c.categories)
        if (rule.name == name) return &rule;
    return nullptr;
}

bool has_code(const CategoryConversion& c, OptionIssueCode code) {
    for (const OptionIssue& issue : c.issues)
        if (issue.code == code) return true;
    return false;
}

std::vector<std::string> names_of(const CategoryConversion& c) {
    std::vector<std::string> names;
    for (const NormalizedCategory& rule : c.categories)
        names.push_back(rule.name);
    return names;
}

std::string realistic_python_dict() {
    return R"JSON({
  "Video": {"folder": "Video", "extensions": "mp4 mkv webm"},
  "Compressed": {"folder": "ArchivesStuff", "extensions": "zip 7z"},
  "Custom": {"folder": "Special/Nested",
             "extensions": ".PDF pdf txt",
             "domains": "example.org *.cdn.example.org",
             "min_size": 1024, "max_size": 1048576},
  "Manual": {"folder": "ManualStuff", "extensions": ""},
  "BadEntry": 42,
  "BadFolder": {"folder": "..\\Escape", "extensions": "xyz"},
  "AbsFolder": {"folder": "C:\\evil", "extensions": "bin"},
  "NoFolder": {"extensions": "docx"}
})JSON";
}

void defaults_expand() {
    // Python _apply_categories({}) yields the six DEFAULT_RULES (Archives
    // renamed Compressed), so {} converts to those rules, never to "[]".
    for (const char* text : {"{}", ""}) {
        CategoryConversion c = convert_python_categories(text);
        assert(c.ok);
        assert((names_of(c) == std::vector<std::string>{
                     "Video", "Music", "Compressed", "Programs",
                     "Documents", "Images"}));
        const NormalizedCategory* video = find_cat(c, "Video");
        assert(video && video->folder == "Video" &&
               video->extensions ==
                   "mp4 mkv webm avi mov flv wmv m4v ts m3u8 mpd");
        const NormalizedCategory* compressed = find_cat(c, "Compressed");
        assert(compressed && compressed->folder == "Compressed" &&
               compressed->extensions == "zip rar 7z tar gz bz2 xz zst iso");
        assert(c.json.rfind("[", 0) == 0 && c.json.back() == ']');
    }
}

void realistic_dict() {
    CategoryConversion c = convert_python_categories(realistic_python_dict());
    assert(c.ok);
    // Defaults first (DEFAULT_RULES order), then extras in document order;
    // Manual (no criteria) and BadEntry (not an object) dropped.
    assert((names_of(c) == std::vector<std::string>{
                 "Video", "Music", "Compressed", "Programs", "Documents",
                 "Images", "Custom", "BadFolder", "AbsFolder", "NoFolder"}));
    const NormalizedCategory* video = find_cat(c, "Video");
    assert(video && video->extensions == "mp4 mkv webm"); // dict overrides
    const NormalizedCategory* music = find_cat(c, "Music");
    assert(music && music->extensions == "mp3 flac wav ogg m4a aac opus");
    const NormalizedCategory* compressed = find_cat(c, "Compressed");
    assert(compressed && compressed->folder == "ArchivesStuff" &&
           compressed->extensions == "zip 7z");
    const NormalizedCategory* custom = find_cat(c, "Custom");
    assert(custom && custom->folder == "Special/Nested" &&
           custom->extensions == "pdf txt" && // .PDF deduped, dot stripped
           custom->domains == "example.org *.cdn.example.org" &&
           custom->min_size && *custom->min_size == 1024 &&
           custom->max_size && *custom->max_size == 1048576);
    assert(!find_cat(c, "Manual") && !find_cat(c, "BadEntry"));
    assert(has_code(c, OptionIssueCode::category_entry_dropped));
    assert(has_code(c, OptionIssueCode::category_no_criteria));
    // Unsafe folders fall back like Python safe_folder (extras: the name).
    const NormalizedCategory* bad = find_cat(c, "BadFolder");
    assert(bad && bad->folder == "BadFolder" && bad->extensions == "xyz");
    const NormalizedCategory* absf = find_cat(c, "AbsFolder");
    assert(absf && absf->folder == "AbsFolder");
    // Missing folder on an extra rule falls back to the category name.
    const NormalizedCategory* nofolder = find_cat(c, "NoFolder");
    assert(nofolder && nofolder->folder == "NoFolder" &&
           nofolder->extensions == "docx");
    assert(has_code(c, OptionIssueCode::category_folder_unsafe));
}

void archives_key_quirk() {
    // _apply_categories looks defaults up by the renamed name, so an
    // "Archives" dict entry does not override Compressed; it is appended
    // as an extra rule (exactly the live Python behaviour).
    CategoryConversion c = convert_python_categories(
        R"JSON({"Archives": {"folder": "MyArchives", "extensions": "rar"}})JSON");
    assert(c.ok && c.categories.size() == 7);
    const NormalizedCategory* compressed = find_cat(c, "Compressed");
    assert(compressed && compressed->folder == "Compressed" &&
           compressed->extensions == "zip rar 7z tar gz bz2 xz zst iso");
    const NormalizedCategory* archives = find_cat(c, "Archives");
    assert(archives && archives->folder == "MyArchives" &&
           archives->extensions == "rar");
    assert(c.categories.back().name == "Archives");
}

void empty_default_disables() {
    CategoryConversion c = convert_python_categories(
        R"JSON({"Video": {"folder": "Video", "extensions": ""}})JSON");
    assert(c.ok);
    assert(!find_cat(c, "Video")); // present-but-empty: no criteria, dropped
    assert(find_cat(c, "Music"));  // other defaults untouched
    assert(has_code(c, OptionIssueCode::category_no_criteria));
}

void sizes_and_aliases() {
    CategoryConversion c = convert_python_categories(R"JSON({
  "StrSizes": {"extensions": "bin", "min_size": "2048", "max_size": 4096,
               "hosts": "files.example.org"},
  "FloatSize": {"extensions": "iso", "min_size": 1.5, "max_size": "nope"},
  "Inverted": {"extensions": "dat", "min_size": 100, "max_size": 50},
  "NegSize": {"extensions": "log", "min_size": -5},
  "ArrExt": {"extensions": ["MP4", "mkv"],
             "domains": ["a.example", "b.example"]},
  "CatHolder": {"folder": "Media/{category}", "extensions": "png"}
})JSON");
    assert(c.ok);
    const NormalizedCategory* str = find_cat(c, "StrSizes");
    assert(str && str->min_size && *str->min_size == 2048 &&
           str->max_size && *str->max_size == 4096 &&
           str->domains == "files.example.org"); // "hosts" alias -> domains
    const NormalizedCategory* flt = find_cat(c, "FloatSize");
    assert(flt && flt->extensions == "iso" && !flt->min_size && !flt->max_size);
    assert(!find_cat(c, "Inverted")); // min > max can never match: dropped
    const NormalizedCategory* neg = find_cat(c, "NegSize");
    assert(neg && neg->extensions == "log" && !neg->min_size); // clamped off
    const NormalizedCategory* arr = find_cat(c, "ArrExt");
    assert(arr && arr->extensions == "mp4 mkv" &&
           arr->domains == "a.example b.example");
    const NormalizedCategory* holder = find_cat(c, "CatHolder");
    assert(holder && holder->folder == "Media/{category}");
    assert(has_code(c, OptionIssueCode::value_clamped));
    assert(has_code(c, OptionIssueCode::category_entry_dropped));
}

void invalid_inputs() {
    CategoryConversion bad = convert_python_categories("{bad");
    assert(!bad.ok && bad.json.empty() && bad.categories.empty());
    assert(has_code(bad, OptionIssueCode::invalid_categories_json));
    for (const OptionIssue& issue : bad.issues)
        if (issue.code == OptionIssueCode::invalid_categories_json)
            assert(issue.is_error);
    CategoryConversion scalar = convert_python_categories("42");
    assert(!scalar.ok &&
           has_code(scalar, OptionIssueCode::invalid_categories_json));
    // Already-native array input: normalized through, with a note.
    CategoryConversion arr = convert_python_categories(R"JSON(
        [{"name": "A", "folder": "A", "extensions": "MP4 mp4 .mkv MKV"}])JSON");
    assert(arr.ok && arr.categories.size() == 1 &&
           arr.categories[0].extensions == "mp4 mkv");
    assert(has_code(arr, OptionIssueCode::category_entry_dropped));
}

void normalize_native() {
    CategoryConversion c = normalize_native_categories(R"JSON([
      {"name": "Video", "folder": "Video", "extensions": ".MP4 mp4 mkv"},
      {"name": "video", "folder": "V2", "extensions": "avi"},
      {"name": "Bad", "folder": "..\\Escape", "extensions": "xyz",
       "min_size": -10, "max_size": 0},
      {"name": "Inverted", "folder": "Inv", "extensions": "bin",
       "min_size": 100, "max_size": 50},
      {"name": "Manual", "folder": "ManualStuff"},
      42,
      {"folder": "NoName", "extensions": "pdf"},
      {"name": "MimeOnly", "folder": "Mime", "mime": "video/*"}
    ])JSON");
    assert(c.ok);
    assert((names_of(c) ==
            std::vector<std::string>{"Video", "Bad", "MimeOnly"}));
    assert(c.categories[0].extensions == "mp4 mkv"); // case-insensitive dedupe
    assert(c.categories[1].folder == "Bad" && !c.categories[1].min_size &&
           !c.categories[1].max_size); // unsafe folder + clamped sizes
    assert(c.categories[2].mime == "video/*"); // mime-only kept (router note)
    assert(has_code(c, OptionIssueCode::value_clamped));
    assert(has_code(c, OptionIssueCode::category_entry_dropped));
    assert(has_code(c, OptionIssueCode::category_no_criteria));
    assert(has_code(c, OptionIssueCode::category_folder_unsafe));
    // Empty text stays empty (native hardcoded defaults); "[]" stays "[]".
    CategoryConversion empty = normalize_native_categories("");
    assert(empty.ok && empty.json.empty() && empty.categories.empty());
    CategoryConversion brackets = normalize_native_categories("[]");
    assert(brackets.ok && brackets.json == "[]");
    CategoryConversion dict = normalize_native_categories(
        "{\"Video\":{\"folder\":\"Video\"}}");
    assert(!dict.ok &&
           has_code(dict, OptionIssueCode::invalid_categories_json));
}

void round_trip() {
    CategoryConversion c = convert_python_categories(realistic_python_dict());
    assert(c.ok);
    // The converted text validates unchanged through ui_parity...
    std::vector<NormalizedCategory> cats;
    std::string normalized;
    std::vector<OptionIssue> issues;
    assert(validate_categories_json(c.json, cats, normalized, issues));
    assert(normalized == c.json);
    assert(cats.size() == c.categories.size());
    for (std::size_t i = 0; i < cats.size(); ++i) {
        assert(cats[i].name == c.categories[i].name &&
               cats[i].folder == c.categories[i].folder &&
               cats[i].extensions == c.categories[i].extensions &&
               cats[i].domains == c.categories[i].domains &&
               cats[i].min_size == c.categories[i].min_size &&
               cats[i].max_size == c.categories[i].max_size);
    }
    // ...and normalization is idempotent.
    CategoryConversion again = normalize_native_categories(c.json);
    assert(again.ok && again.json == c.json);
    CategoryConversion twice = convert_python_categories(c.json);
    assert(twice.ok && twice.json == c.json);
}

void unsafe_folder_variants() {
    CategoryConversion c = convert_python_categories(R"JSON({
  "Up": {"folder": "../Escape", "extensions": "a1"},
  "Rooted": {"folder": "/abs/path", "extensions": "a2"},
  "DriveRel": {"folder": "C:evil", "extensions": "a3"},
  "InnerDotDot": {"folder": "Sub/../Video", "extensions": "a4"},
  "PlainNested": {"folder": "Special/Nested", "extensions": "a5"}
})JSON");
    assert(c.ok);
    assert(find_cat(c, "Up")->folder == "Up");
    assert(find_cat(c, "Rooted")->folder == "Rooted");
    assert(find_cat(c, "DriveRel")->folder == "DriveRel");
    // Stricter than Python safe_folder (which allows an internal ".." that
    // stays inside the base); mirrors ui_parity / route_output.
    assert(find_cat(c, "InnerDotDot")->folder == "InnerDotDot");
    assert(find_cat(c, "PlainNested")->folder == "Special/Nested");
}

} // namespace

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "defaults") defaults_expand();
    else if (name == "realistic") realistic_dict();
    else if (name == "archives") archives_key_quirk();
    else if (name == "empty_default") empty_default_disables();
    else if (name == "sizes") sizes_and_aliases();
    else if (name == "invalid") invalid_inputs();
    else if (name == "normalize") normalize_native();
    else if (name == "round_trip") round_trip();
    else if (name == "unsafe") unsafe_folder_variants();
    else return 2;
    std::cout << "ok\n";
}
"""


class NativeCategoryMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-category-migration-")
        source = pathlib.Path(cls.temp.name) / "category_migration_fixture.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "category_migration_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++17", "-O0", "-I",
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

    def test_defaults_expand_like_apply_categories(self):
        self.check("defaults")

    def test_realistic_python_dict(self):
        self.check("realistic")

    def test_archives_key_quirk(self):
        self.check("archives")

    def test_empty_default_extensions_disable_default(self):
        self.check("empty_default")

    def test_sizes_hosts_alias_and_array_fields(self):
        self.check("sizes")

    def test_invalid_inputs_and_array_passthrough(self):
        self.check("invalid")

    def test_normalize_native_categories(self):
        self.check("normalize")

    def test_round_trip_through_ui_validator(self):
        self.check("round_trip")

    def test_unsafe_folder_variants(self):
        self.check("unsafe")

    def test_harness_defaults_match_live_python_defaults(self):
        # The C++ defaults table must stay in sync with core/categories.py.
        header = (ROOT / "native" / "category_parity.h").read_text(
            encoding="utf-8")
        for rule in DEFAULT_RULES:
            self.assertIn(rule["extensions"], header)
        self.assertIn('"Compressed", "Compressed"', header)

    def test_header_reuses_ui_validator_and_is_pure(self):
        text = (ROOT / "native" / "category_parity.h").read_text(
            encoding="utf-8")
        self.assertIn('#include "ui_parity.h"', text)
        self.assertIn("validate_categories_json", text)
        self.assertIn("convert_python_categories", text)
        self.assertIn("normalize_native_categories", text)
        for banned in ("#include <windows", "#include <winhttp",
                       "#include <winsock"):
            self.assertNotIn(banned, text.lower())


if __name__ == "__main__":
    unittest.main()
