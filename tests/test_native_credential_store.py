"""Native DPAPI credential store (native/credential_store.h).

Zig harness mirroring tests/test_native_python_migration.py style:
a C++ fixture is compiled with zig c++ (-lcrypt32: CryptProtectData /
CryptUnprotectData, already in native/build.ps1) and driven per
scenario. DPAPI round-trips therefore run for real on this machine /
Windows user, exactly like core/credentials.py's encrypt/decrypt.

Python semantics mirrored (see core/credentials.py,
core/downloader.py:303-313, app/dialogs.py:302-325 and
tests/test_idm_features.py CredentialTests):
  * entropy NULL, flags 0 -- Python _crypt passes neither, so native
    blobs must unprotect in Python and vice versa (interop scenarios
    prove both directions with real Python-produced blobs);
  * blob plaintext is "user\\npassword" UTF-8, stored base64 in the
    "blob" field next to "url"/"user";
  * find: scheme+host case-insensitive, port optional-equality,
    path prefix on a '/' boundary, longest saved path wins;
  * consumption: Authorization: Basic ... injected only when no
    Authorization header is already present.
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
from core.credentials import decrypt, make_blob  # noqa: E402

HARNESS = r"""
#include "credential_store.h"
#include <cassert>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>
using namespace credential_store;

namespace {

bool contains(const std::string& haystack, const std::string& needle) {
    return haystack.find(needle) != std::string::npos;
}

std::vector<CredentialEntry> alice_logins() {
    DpapiError err = DpapiError::ok;
    std::vector<CredentialEntry> entries;
    assert(add_login(entries, "https://site.test/files/", "alice",
                     "s3cret", &err) == AddResult::added);
    assert(err == DpapiError::ok);
    return entries;
}

void dpapi_roundtrip() {
    // Standalone password protect/unprotect (Python encrypt/decrypt).
    DpapiResult protected_pw = protect_password("s3cret");
    assert(protected_pw.ok() && !protected_pw.value.empty());
    assert(!contains(protected_pw.value, "s3cret"));
    DpapiResult plain = unprotect_password(protected_pw.value);
    assert(plain.ok() && plain.value == "s3cret");

    // Unicode (UTF-8 bytes: pässwörd + lock emoji) round-trips.
    const std::string unicode_pw =
        "p\xC3\xA4ssw\xC3\xB6rd \xF0\x9F\x94\x90";
    DpapiResult protected_uni = protect_password(unicode_pw);
    assert(protected_uni.ok());
    DpapiResult plain_uni = unprotect_password(protected_uni.value);
    assert(plain_uni.ok() && plain_uni.value == unicode_pw);

    // Empty standalone password mirrors Python _crypt -> None.
    assert(protect_password("").error == DpapiError::empty);
    assert(unprotect_password("").error == DpapiError::empty);

    // Combined blob: empty *password* still works via "user\n".
    DpapiResult blob = make_blob("alice", "");
    assert(blob.ok());
    BlobResult parsed = parse_blob(blob.value);
    assert(parsed.ok() && parsed.user == "alice" && parsed.password.empty());

    // Password containing a newline/colons survives the first-\n split.
    DpapiResult blob2 = protect_blob("alice", "a:b\nc");
    assert(blob2.ok());
    BlobResult parsed2 = parse_blob(blob2.value);
    assert(parsed2.ok() && parsed2.user == "alice" &&
           parsed2.password == "a:b\nc");
}

void dpapi_errors() {
    // Bad base64 is a typed error, never a crash.
    assert(unprotect_password("!!!not-base64!!!").error ==
           DpapiError::bad_base64);
    assert(unprotect_password("abc=def").error == DpapiError::bad_base64);
    assert(unprotect_password("a").error == DpapiError::bad_base64);

    DpapiResult blob = protect_password("s3cret");
    assert(blob.ok());
    // Tampered (flip a middle base64 char to another valid char):
    // DPAPI HMAC check must fail closed with a typed error.
    std::string tampered = blob.value;
    char& flip = tampered[tampered.size() / 2];
    flip = flip == 'A' ? 'B' : 'A';
    DpapiResult bad = unprotect_password(tampered);
    assert(!bad.ok() && bad.value.empty());
    assert(bad.error == DpapiError::dpapi_failed ||
           bad.error == DpapiError::wrong_user_or_machine);
    // Truncated blob: typed error, no crash.
    std::string truncated = blob.value.substr(0, blob.value.size() / 2);
    assert(!unprotect_password(truncated).ok());

    // Decryptable blob without the user\npassword separator.
    DpapiResult no_sep = protect_password("no-newline-here");
    assert(no_sep.ok());
    assert(parse_blob(no_sep.value).error ==
           DpapiError::missing_separator);
}

void base64_vectors() {
    assert(base64_encode("") == "");
    assert(base64_encode("f") == "Zg==");
    assert(base64_encode("fo") == "Zm8=");
    assert(base64_encode("foo") == "Zm9v");
    assert(base64_encode("foobar") == "Zm9vYmFy");
    std::string out;
    assert(base64_decode("Zm9vYmFy", out) && out == "foobar");
    assert(base64_decode("Zg==", out) && out == "f");
    assert(base64_decode("Zm8", out) && out == "fo");  // unpadded tolerated
    assert(!base64_decode("Zm9$", out));
    assert(!base64_decode("Z====", out));
    assert(!base64_decode("Zm 9v", out));  // whitespace rejected
}

void json_roundtrip_and_legacy() {
    auto entries = alice_logins();
    entries.push_back({"https://legacy.test/", "bob", ""});  // no blob
    const std::string text = serialize_entries_json(entries);
    assert(contains(text, "\"blob\":\""));
    // Legacy row serializes WITHOUT a blob field (Python/pre-migration shape).
    assert(contains(text,
        "{\"url\":\"https://legacy.test/\",\"user\":\"bob\"}"));
    ParseResult parsed = parse_entries_json(text);
    assert(parsed.ok() && parsed.entries == entries);

    // Legacy url/user-only rows parse with an empty blob.
    ParseResult legacy = parse_entries_json(
        R"([{"url":"https://example.com","user":"alice"}])");
    assert(legacy.ok() && legacy.entries.size() == 1);
    assert(legacy.entries[0].user == "alice");
    assert(legacy.entries[0].protected_blob_b64.empty());

    // "username" alias honoured (native/main.cpp legacy fallback).
    ParseResult alias = parse_entries_json(
        R"([{"url":"https://example.com","username":"carol"}])");
    assert(alias.ok() && alias.entries[0].user == "carol");

    // Empty array + escaping of quotes/backslashes in URLs/users.
    assert(parse_entries_json("[]").ok());
    std::vector<CredentialEntry> tricky = {
        {"https://x.test/a\"b", "u\\ser", ""}};
    ParseResult reparsed =
        parse_entries_json(serialize_entries_json(tricky));
    assert(reparsed.ok() && reparsed.entries == tricky);
}

void json_errors() {
    assert(parse_entries_json("{not json").error ==
           ParseError::malformed_json);
    assert(parse_entries_json("").error == ParseError::malformed_json);
    assert(parse_entries_json("{}").error == ParseError::not_array);
    assert(parse_entries_json("\"x\"").error == ParseError::not_array);
    ParseResult non_object = parse_entries_json("[42]");
    assert(non_object.error == ParseError::entry_not_object &&
           non_object.entry_index == 0);
    assert(parse_entries_json(R"([{"user":"alice"}])").error ==
           ParseError::missing_url);
    assert(parse_entries_json(R"([{"url":"","user":"alice"}])").error ==
           ParseError::missing_url);
    assert(parse_entries_json(R"([{"url":42,"user":"alice"}])").error ==
           ParseError::wrong_field_type);
    assert(parse_entries_json(
               R"([{"url":"https://x.test","blob":7}])").error ==
           ParseError::wrong_field_type);
    // Duplicate keys are rejected by the shared Json parser.
    assert(parse_entries_json(
               R"([{"url":"https://x.test","url":"https://y.test"}])")
               .error == ParseError::malformed_json);
    // Good entry before a bad one still fails the whole parse closed.
    ParseResult mixed = parse_entries_json(
        R"([{"url":"https://x.test","user":"a"},7])");
    assert(mixed.error == ParseError::entry_not_object &&
           mixed.entry_index == 1 && mixed.entries.empty());
}

void store_ops() {
    DpapiError err = DpapiError::ok;
    std::vector<CredentialEntry> entries;
    assert(add_login(entries, "", "alice", "s3cret", &err) ==
           AddResult::invalid_url);
    assert(err == DpapiError::invalid_input && entries.empty());

    assert(add_login(entries, "https://site.test/files/", "alice",
                     "s3cret", &err) == AddResult::added);
    // Re-add same URL+user (case-insensitive scheme/host) replaces.
    assert(add_login(entries, "HTTPS://SITE.TEST/files/", "alice",
                     "newpw", &err) == AddResult::replaced);
    assert(entries.size() == 1);
    auto found = find_login(entries, "https://site.test/files/movie.mp4");
    assert(found && found->password == "newpw");
    // Different user at the same URL coexists; different path for the
    // same user coexists (replacement needs path equality too).
    assert(add_login(entries, "https://site.test/files/", "bob",
                     "bobpw", &err) == AddResult::added);
    assert(add_login(entries, "https://site.test/other/", "alice",
                     "otherpw", &err) == AddResult::added);
    assert(entries.size() == 3);

    // remove(url, user) then remove(url) then remove_entry_at parity.
    assert(remove_entries(entries, "https://site.test/files/",
                          "alice") == 1);
    assert(entries.size() == 2);
    assert(remove_entries(entries, "https://site.test/files/") == 1);
    assert(entries.size() == 1);
    assert(!remove_entry_at(entries, 5));
    assert(remove_entry_at(entries, 0) && entries.empty());
    assert(remove_entries(entries, "https://site.test/") == 0);

    // Blob-less upsert (legacy row) is stored but never authenticates.
    assert(upsert_entry(entries, {"https://legacy.test/", "carol", ""}) ==
           AddResult::added);
    assert(!find_login(entries, "https://legacy.test/x.bin"));
}

void find_semantics() {
    // Mirrors tests/test_idm_features.py CredentialTests (lines 43-55).
    auto entries = alice_logins();
    auto hit = find_login(entries, "https://site.test/files/movie.mp4");
    assert(hit && hit->user == "alice" && hit->password == "s3cret");
    assert(!find_login(entries, "https://other.test/files/movie.mp4"));
    assert(!find_login(entries, "http://site.test/files/movie.mp4"));
    assert(!find_login(entries, "https://site.test:8443/files/movie.mp4"));

    // Scheme/host case-insensitive; path is case-sensitive.
    assert(find_login(entries, "HTTPS://SITE.TEST/files/movie.mp4"));
    assert(!find_login(entries, "https://site.test/FILES/movie.mp4"));
    // Path must be equal or under saved + '/': "/files2" is outside.
    assert(!find_login(entries, "https://site.test/files2/movie.mp4"));
    // Python: "/files" != "/files/" and lacks the "/files/" prefix.
    assert(!find_login(entries, "https://site.test/files"));
    assert(find_login(entries, "https://site.test/files/"));

    // Port semantics: implicit != explicit (even the scheme default).
    DpapiError err = DpapiError::ok;
    std::vector<CredentialEntry> ported;
    assert(add_login(ported, "https://site.test:443/f/", "alice",
                     "s3cret", &err) == AddResult::added);
    assert(find_login(ported, "https://site.test:443/f/x.bin"));
    assert(!find_login(ported, "https://site.test/f/x.bin"));

    // Most specific (longest saved path) wins; callback form agrees.
    std::vector<CredentialEntry> layered;
    assert(add_login(layered, "https://site.test/", "root", "rootpw",
                     &err) == AddResult::added);
    assert(add_login(layered, "https://site.test/files/", "alice",
                     "s3cret", &err) == AddResult::added);
    auto deep = find_login(layered, "https://site.test/files/movie.mp4");
    assert(deep && deep->user == "alice");
    auto shallow = find_login(layered, "https://site.test/other/x.bin");
    assert(shallow && shallow->user == "root" &&
           shallow->password == "rootpw");
    std::string cb_user, cb_pw;
    assert(find_login_with_callback(layered,
        "https://site.test/files/movie.mp4",
        [&](const std::string& u, const std::string& p) {
            cb_user = u; cb_pw = p;
        }));
    assert(cb_user == "alice" && cb_pw == "s3cret");
    assert(!find_login_with_callback(layered, "https://nope.test/x",
        [&](const std::string&, const std::string&) {}));

    // Saved "/files" (no trailing slash) also prefixes on a boundary.
    std::vector<CredentialEntry> bare;
    assert(add_login(bare, "https://site.test/files", "alice", "s3cret",
                     &err) == AddResult::added);
    assert(find_login(bare, "https://site.test/files/movie.mp4"));
    assert(!find_login(bare, "https://site.test/files2"));

    // A tampered-blob entry is skipped, falling back to a valid one.
    layered[1].protected_blob_b64[0] =
        layered[1].protected_blob_b64[0] == 'A' ? 'B' : 'A';
    auto fallback = find_login(layered,
                               "https://site.test/files/movie.mp4");
    assert(fallback && fallback->user == "root");
}

void headers_injection() {
    auto entries = alice_logins();
    std::map<std::string, std::string> headers{{"User-Agent", "UA/1.0"}};
    assert(apply_to_headers(entries,
                            "https://site.test/files/movie.mp4", headers));
    // base64("alice:s3cret") -- the exact token downloader.py builds.
    assert(headers["Authorization"] == "Basic YWxpY2U6czNjcmV0");

    // An existing Authorization (any case) is never overwritten.
    std::map<std::string, std::string> existing{
        {"authorization", "Bearer keepme"}};
    assert(!apply_to_headers(entries,
                             "https://site.test/files/movie.mp4", existing));
    assert(existing.size() == 1 &&
           existing["authorization"] == "Bearer keepme");

    // No match: map untouched.
    std::map<std::string, std::string> plain{{"Accept", "*/*"}};
    assert(!apply_to_headers(entries, "https://other.test/x", plain));
    assert(plain.size() == 1 && plain.count("Authorization") == 0);

    // Builder round-trips credentials containing ':' and unicode.
    const std::string header =
        make_basic_authorization_header("alice", "p:a:ss");
    assert(header.rfind("Basic ", 0) == 0);
    std::string decoded;
    assert(base64_decode(header.substr(6), decoded) &&
           decoded == "alice:p:a:ss");
}

void secrets_never_in_public_views() {
    const std::string secret = "UniqueSecretPw123!";
    DpapiError err = DpapiError::ok;
    std::vector<CredentialEntry> entries;
    assert(add_login(entries, "https://site.test/files/", "alice",
                     secret, &err) == AddResult::added);

    // Encoded settings blob: no plaintext password substring anywhere.
    const std::string blob = encode_entries_blob(entries);
    assert(!contains(blob, secret));
    assert(!contains(blob, "UniqueSecretPw"));  // not even a prefix chunk
    ParseResult decoded = decode_entries_blob(blob);
    assert(decoded.ok() && decoded.entries == entries);

    // Public listing + serialization carry url/user only: no password,
    // no blob material.
    auto pub = list_public(entries);
    assert(pub.size() == 1 && pub[0].url == "https://site.test/files/" &&
           pub[0].user == "alice");
    const std::string pub_json = serialize_public_json(entries);
    assert(!contains(pub_json, secret));
    assert(!contains(pub_json, "blob"));
    assert(!contains(pub_json, entries[0].protected_blob_b64));
}

// Read a whole file (interop fixtures are plain text paths).
std::string read_file(const char* path) {
    std::ifstream in(path);
    assert(in.good());
    return std::string(std::istreambuf_iterator<char>(in),
                       std::istreambuf_iterator<char>());
}

void interop_in(const char* path) {
    // Blob produced by Python core.credentials.make_blob("alice","s3cret")
    // on this machine: native DPAPI must unprotect it (entropy NULL,
    // flags 0 -- exactly Python's _crypt parameters).
    BlobResult parsed = parse_blob(read_file(path));
    assert(parsed.ok() && parsed.user == "alice" &&
           parsed.password == "s3cret");
}

void interop_out(const char* path) {
    // Blob native produces must decrypt in Python (checked by the
    // Python test via core.credentials.decrypt).
    DpapiResult blob = make_blob("alice", "s3cret");
    assert(blob.ok());
    std::ofstream out(path);
    assert(out.good());
    out << blob.value;
}

void settings_blob() {
    assert(std::string(kSettingsKey) == "site_logins_v1");
    // Absent setting decodes as an empty list; garbage is typed error.
    ParseResult absent = decode_entries_blob("");
    assert(absent.ok() && absent.entries.empty());
    assert(decode_entries_blob("{oops").error ==
           ParseError::malformed_json);
    auto entries = alice_logins();
    ParseResult round = decode_entries_blob(encode_entries_blob(entries));
    assert(round.ok() && round.entries == entries);
    // The legacy "site_logins" shape decodes through the same path.
    ParseResult legacy = decode_entries_blob(
        R"([{"url":"https://example.com","user":"alice"}])");
    assert(legacy.ok() && legacy.entries.size() == 1 &&
           !legacy.entries[0].has_blob());
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string name(argv[1]);
    if (name == "dpapi") dpapi_roundtrip();
    else if (name == "errors") dpapi_errors();
    else if (name == "base64") base64_vectors();
    else if (name == "json") json_roundtrip_and_legacy();
    else if (name == "json_errors") json_errors();
    else if (name == "store") store_ops();
    else if (name == "find") find_semantics();
    else if (name == "headers") headers_injection();
    else if (name == "secrets") secrets_never_in_public_views();
    else if (name == "settings") settings_blob();
    else if (name == "interop_in") {
        if (argc != 3) return 2;
        interop_in(argv[2]);
    } else if (name == "interop_out") {
        if (argc != 3) return 2;
        interop_out(argv[2]);
    } else return 2;
    std::cout << "ok\n";
}
"""


class NativeCredentialStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-cred-store-")
        source = pathlib.Path(cls.temp.name) / "credential_store_fixture.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "credential_store_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I",
                 str(ROOT / "native"), str(source), "-lcrypt32",
                 "-o", str(cls.exe)],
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

    def check(self, scenario, *extra):
        run = subprocess.run(
            [str(self.exe), scenario, *extra],
            capture_output=True, text=True, timeout=30,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_dpapi_round_trip_unicode_and_empty(self):
        self.check("dpapi")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_dpapi_tamper_and_bad_input_errors(self):
        self.check("errors")

    def test_base64_vectors(self):
        self.check("base64")

    def test_json_round_trip_and_legacy_rows(self):
        self.check("json")

    def test_json_malformed_entries_typed_errors(self):
        self.check("json_errors")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_store_add_replace_remove(self):
        self.check("store")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_find_login_semantics_mirror_python(self):
        self.check("find")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_basic_authorization_header_injection(self):
        self.check("headers")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_secret_never_in_blob_or_public_listing(self):
        self.check("secrets")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_settings_blob_key_and_decode(self):
        self.check("settings")

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_python_blob_unprotects_in_native(self):
        blob = make_blob("alice", "s3cret")
        self.assertIsNotNone(blob)
        fixture = pathlib.Path(self.temp.name) / "python_blob.txt"
        fixture.write_text(blob, encoding="ascii")
        self.check("interop_in", str(fixture))

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_native_blob_unprotects_in_python(self):
        fixture = pathlib.Path(self.temp.name) / "native_blob.txt"
        self.check("interop_out", str(fixture))
        blob = fixture.read_text(encoding="ascii").strip()
        self.assertNotIn("s3cret", blob)
        self.assertEqual(decrypt(blob), "alice\ns3cret")

    def test_header_interop_contract_and_link_need(self):
        # Entropy/flags must stay exactly Python's (NULL / 0): the
        # header documents this, and build.ps1 already links crypt32.
        header = (ROOT / "native" / "credential_store.h").read_text(
            encoding="utf-8")
        for needle in ("CryptProtectData", "CryptUnprotectData",
                       "site_logins_v1", '"blob"', "LocalFree",
                       "SecureZeroMemory", "-lcrypt32"):
            self.assertIn(needle, header, needle)
        build = (ROOT / "native" / "build.ps1").read_text(encoding="utf-8")
        self.assertIn("-lcrypt32", build)


if __name__ == "__main__":
    unittest.main()
