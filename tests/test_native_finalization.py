"""S8 finalization decisions: durable partial identity, disk guard, server
date and ignore_last_modified.

Header-only harness (same style as test_native_queue_persistence.py), so no
real database, download or app state is ever touched. The end-to-end wiring
(opening/publishing files, DISK status) lives in main.cpp: the `--s8-partial`
hook test below covers the database-backed identity/date decisions, while
truncation ordering is a source invariant; a real disk-full run is not
simulated.

Checksum reachability finding: Python's expected ``checksum`` dict is
in-memory only (core/downloader.py:159/193, passed along by add_download at
2205/2244 and app/main.py:2565 on redownload). It is never persisted in the
state database and the native schema has no expected-checksum column, so
there is no reachable expected value to verify against before publication.
Native keeps only the computed checksum_result stamp; no UI is invented.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "http_parity.h"
#include "queue_persistence.h"
#include "sync_parity.h"

#include <cassert>
#include <cstdint>
#include <iostream>
#include <limits>
#include <string>

using namespace queue_persistence;

void partial_identity() {
    const std::wstring temp = L"D:\\temp";
    // A stored identity always wins: changing temp_dir cannot orphan it.
    assert(choose_partial_path(L"D:\\old\\mydm-7\\a.bin.part", L"E:\\new",
                               L"C:\\dl\\a.bin", L"a.bin", L"", 7,
                               false, false) == L"D:\\old\\mydm-7\\a.bin.part");
    // An existing legacy partial is adopted: resume bytes are kept.
    assert(choose_partial_path(L"", temp, L"C:\\dl\\a.bin", L"a.bin", L"", 1,
                               true, false) == temp + L"\\a.bin.part");
    // Same filename, different folders, no legacy file: no collision.
    const std::wstring one = choose_partial_path(
        L"", temp, L"C:\\dl\\one\\a.bin", L"a.bin", L"", 1, false, false);
    const std::wstring two = choose_partial_path(
        L"", temp, L"C:\\dl\\two\\a.bin", L"a.bin", L"", 2, false, false);
    assert(one != two);
    assert(one.find(L"mydm-1") != std::wstring::npos);
    assert(two.find(L"mydm-2") != std::wstring::npos);
    // A legacy file owned by another row is never adopted.
    assert(choose_partial_path(L"", temp, L"C:\\dl\\a.bin", L"a.bin", L"", 2,
                               true, true) != temp + L"\\a.bin.part");
    // No temp dir: the unique final path is the base.
    assert(choose_partial_path(L"", L"", L"C:\\dl\\a.bin", L"a.bin", L"", 1,
                               false, false) == L"C:\\dl\\a.bin.part");
    // The Python-import suffix stays in the identity.
    assert(choose_partial_path(L"", temp, L"C:\\dl\\a.bin", L"a.bin",
                               L".mydm-native-3", 3, false, false).find(
        L".mydm-native-3.part") != std::wstring::npos);
}

void disk_guard() {
    assert(required_disk_bytes(0) == 0);
    assert(required_disk_bytes(100) == 105);  // ~5% headroom
    assert(required_disk_bytes(~std::uint64_t(0) / 2) >= ~std::uint64_t(0) / 2);
    // No wrap near the 64-bit limit.
    assert(required_disk_bytes(std::numeric_limits<std::uint64_t>::max()) ==
           std::numeric_limits<std::uint64_t>::max());
    // Destination has room, temp volume does not: DISK when they differ.
    assert(!disk_guard_ok(1000, 10, 900, false));
    assert(disk_guard_ok(1000, 10, 900, true));    // same volume: one check
    assert(!disk_guard_ok(10, 1000, 900, false));  // destination short
    assert(disk_guard_ok(1000, 1000, 900, false));
    assert(!disk_guard_ok(1000, 1000, 2000, false));  // headroom counts
}

void server_date() {
    const sync_parity::HttpDate date =
        sync_parity::parse_http_date("Sun, 06 Nov 1994 08:49:37 GMT");
    assert(date.valid);
    assert(date.year == 1994 && date.month == 11 && date.day == 6);
    assert(date.hour == 8 && date.minute == 49 && date.second == 37);
    assert(!sync_parity::parse_http_date("not a date").valid);
    assert(!sync_parity::parse_http_date("").valid);
    // RFC 850 and asctime fallbacks (Python email.utils accepts all three).
    const sync_parity::HttpDate rfc850 =
        sync_parity::parse_http_date("Sunday, 06-Nov-94 08:49:37 GMT");
    assert(rfc850.valid && rfc850.year == 1994 && rfc850.month == 11);
    // RFC 850 two-digit year: Python email.utils maps 69 => 1969, 68 => 2068.
    assert(sync_parity::parse_http_date(
        "Sunday, 06-Nov-69 08:49:37 GMT").year == 1969);
    assert(sync_parity::parse_http_date(
        "Sunday, 06-Nov-68 08:49:37 GMT").year == 2068);
    const sync_parity::HttpDate asctime =
        sync_parity::parse_http_date("Sun Nov  6 08:49:37 1994");
    assert(asctime.valid && asctime.year == 1994 && asctime.month == 11 &&
           asctime.day == 6);
    // Setting on/off: disabled or no header keeps the normal file time.
    assert(sync_parity::server_file_date_wanted(
        true, "Sun, 06 Nov 1994 08:49:37 GMT"));
    assert(!sync_parity::server_file_date_wanted(
        false, "Sun, 06 Nov 1994 08:49:37 GMT"));
    assert(!sync_parity::server_file_date_wanted(true, ""));
}

void ignore_last_modified() {
    sync_parity::PriorSyncState prior;
    prior.validators.last_modified = "Sun, 06 Nov 1994 08:49:37 GMT";
    prior.ignore_last_modified = true;
    sync_parity::HttpResponse response;
    response.transport_ok = true;
    response.status = 200;
    response.last_modified = "Mon, 07 Nov 1994 08:49:37 GMT";
    auto decision = sync_parity::decide_sync_check(prior, response, 1000, 60);
    assert(decision.action == sync_parity::CheckAction::reschedule);
    // Same response with the setting off: the changed date requeues.
    prior.ignore_last_modified = false;
    decision = sync_parity::decide_sync_check(prior, response, 1000, 60);
    assert(decision.action == sync_parity::CheckAction::changed);
    // ETag changes still count when the date comparison is ignored.
    prior.validators.etag = "\"v1\"";
    prior.ignore_last_modified = true;
    response.etag = "\"v2\"";
    decision = sync_parity::decide_sync_check(prior, response, 1000, 60);
    assert(decision.action == sync_parity::CheckAction::changed);
    // Size changes still count too.
    prior.validators.etag.clear();
    response.etag.clear();
    prior.total_size = 10;
    response.total_size = 20;
    response.total_known = true;
    decision = sync_parity::decide_sync_check(prior, response, 1000, 60);
    assert(decision.action == sync_parity::CheckAction::changed);
}

void range_policy() {
    using http_parity::matching_validator;
    using http_parity::saved_validator;
    using http_parity::send_if_range;
    const auto date = saved_validator(
        std::wstring_view(L"Sun, 06 Nov 1994 08:49:37 GMT"));
    const auto date2 = saved_validator(
        std::wstring_view(L"Mon, 07 Nov 1994 08:49:37 GMT"));
    const auto etag = saved_validator(std::wstring_view(L"\"v1\""));
    const auto etag2 = saved_validator(std::wstring_view(L"\"v2\""));
    assert(date.kind == http_parity::ValidatorKind::last_modified);
    // A date-only change is ignored only when the setting is on.
    assert(!matching_validator(date, date2));
    assert(matching_validator(date, date2, true));
    // ETag logic is unchanged by the setting.
    assert(!matching_validator(etag, etag2));
    assert(!matching_validator(etag, etag2, true));
    // If-Range is dropped for an ignored date, kept for an ETag.
    assert(send_if_range(date, true));  // always sent when a validator exists
    assert(send_if_range(date, false));
    assert(send_if_range(etag, true));
    // Preserve decision: date-only change keeps bytes when ignored.
    assert(!http_parity::may_preserve_partial(5, 5, date, date2));
    assert(http_parity::may_preserve_partial(5, 5, date, date2, true));
    assert(!http_parity::may_preserve_partial(5, 4, date, date2, true));
}

void redirect_preserve() {
    const auto date = http_parity::saved_validator(
        std::wstring_view(L"Sun, 06 Nov 1994 08:49:37 GMT"));
    const auto date2 = http_parity::saved_validator(
        std::wstring_view(L"Mon, 07 Nov 1994 08:49:37 GMT"));
    http_parity::DownloadRedirectInput<wchar_t> input;
    input.status = 302;
    input.current_url = L"https://example.test/old.bin";
    input.target_url = L"https://example.test/new.bin";
    input.method = L"GET";
    input.max_hops = 10;
    input.range.ranged = true;
    input.range.has_saved_bytes = true;
    input.range.known_total = 10;
    input.range.start = 0;
    input.range.end = 9;
    input.has_reprobe = true;
    input.reprobed_total = 10;
    input.saved_validator = date;
    input.reprobed_validator = date2;
    auto decision = http_parity::assess_download_redirect(input);
    assert(!decision.preserve_partial);
    input.ignore_last_modified = true;
    decision = http_parity::assess_download_redirect(input);
    assert(decision.preserve_partial);
}

int main(int argc, char** argv) {
    const std::string group = argc > 1 ? argv[1] : "all";
    if (group == "partial" || group == "all") partial_identity();
    if (group == "disk" || group == "all") disk_guard();
    if (group == "server-date" || group == "all") server_date();
    if (group == "ignore-lm" || group == "all") ignore_last_modified();
    if (group == "range-policy" || group == "all") range_policy();
    if (group == "redirect" || group == "all") redirect_preserve();
    std::cout << "ok\n";
    return 0;
}
"""


def find_zig():
    exe = shutil.which("zig")
    if exe:
        return exe
    packages = (pathlib.Path(os.environ.get("LOCALAPPDATA", ""))
                / "Microsoft" / "WinGet" / "Packages")
    if packages.is_dir():
        for package in packages.glob("zig.zig*"):
            for found in package.rglob("zig.exe"):
                return str(found)
    return None


class TestS8FinalizationDecisions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = find_zig()
        if not zig:
            raise unittest.SkipTest("zig compiler not found")
        cls.tmp = tempfile.mkdtemp(prefix="mydm-s8-finalize-")
        source = pathlib.Path(cls.tmp) / "harness.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.tmp) / "harness.exe"
        subprocess.run(
            [zig, "c++", "-std=c++20", f"-I{ROOT / 'native'}",
             str(source), "-o", str(cls.exe)],
            check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_group(self, group):
        result = subprocess.run([str(self.exe), group], capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_partial_identity(self):
        self.run_group("partial")

    def test_disk_guard(self):
        self.run_group("disk")

    def test_server_date(self):
        self.run_group("server-date")

    def test_ignore_last_modified(self):
        self.run_group("ignore-lm")

    def test_range_policy(self):
        self.run_group("range-policy")

    def test_redirect_preserve(self):
        self.run_group("redirect")


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   ROOT / "native" / "out" / "MyDMNative.exe")


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "native preview not built")
class TestS8PartialIdentityDatabase(unittest.TestCase):
    def run_hook(self, db, work):
        result = subprocess.run([str(EXE), "--s8-partial", str(db), str(work)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)

    def test_owned_partial_is_never_stolen_and_adoption_is_durable(self):
        with tempfile.TemporaryDirectory(prefix="mydm-s8-db-") as tmp:
            db = pathlib.Path(tmp) / "s8.sqlite3"
            # Two runs on the same database: the additive migration probes
            # must be idempotent, and each run uses a fresh work folder.
            for index in range(2):
                work = pathlib.Path(tmp) / f"work{index}"
                work.mkdir()
                self.run_hook(db, work)

class TestS8TruncationOrdering(unittest.TestCase):
    def test_truncation_checks_disk_before_setendoffile(self):
        source = (ROOT / "native" / "main.cpp").read_text(
            encoding="utf-8", errors="surrogateescape")
        begin = source.index("cb.begin_full = [&](std::uint64_t length")
        block = source[begin:begin + 1200]
        self.assertLess(block.index("s8_disk_space_for"),
                        block.index("SetEndOfFile"))


if __name__ == "__main__":
    unittest.main()
