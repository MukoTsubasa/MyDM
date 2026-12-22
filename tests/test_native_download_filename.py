"""Shared automatic download-name resolution (no network, no app).

Compiles only native/link_parity.h with zig; the same helper is used by the
capture path, Add URL preview and download preparation in main.cpp.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "link_parity.h"
#include <cassert>
#include <iostream>
#include <string>
using namespace link_parity;

int main() {
    const std::string original =
        "https://www.site.test/get_file/1/hash/4687/4687.mp4/";
    const std::string final =
        "https://vcdn1.site.test/remote_control.php?time=1&cv=2&file=%2Fstorage%2F4000%2F4687%2F4687.mp4";

    // 2. Last path segment of the ORIGINAL URL wins when it is media-named.
    FilenameInput in;
    in.original_url = original;
    in.final_url = final;
    in.content_type = "video/mp4";
    assert(resolve_download_filename(in) == "4687.mp4");

    // 3. file= query basename (URL-decoded) when the original is not media.
    FilenameInput query;
    query.original_url = "https://www.site.test/get_file/1/hash/4687/";
    query.final_url = final;
    query.content_type = "video/mp4";
    assert(resolve_download_filename(query) == "4687.mp4");

    // 1. Content-Disposition (filename* before plain filename).
    FilenameInput cd;
    cd.original_url = original;
    cd.final_url = final;
    cd.content_disposition = "attachment; filename=server.php; "
                             "filename*=UTF-8''chosen.mp4";
    cd.content_type = "video/mp4";
    assert(resolve_download_filename(cd) == "chosen.mp4");

    // 4. Page/tab title + MIME extension.
    FilenameInput titled;
    titled.content_type = "video/webm";
    assert(resolve_download_filename(titled, "My Movie") == "My Movie.webm");

    // A '|' title separator becomes '-' (the title's own punctuation).
    assert(resolve_download_filename(titled, "My Movie | Some Site") ==
           "My Movie - Some Site.webm");

    // Opaque storage-token names (hex digest Content-Disposition, long
    // token URL segment, token file= query) lose to a human page title.
    FilenameInput opaque;
    opaque.content_disposition =
        "inline; filename=\"1562c64d7683cde45e184d37701758a3c0119.mp4\"";
    opaque.original_url =
        "https://site.test/get_file/0/o6KMsAlshbYnyG1j1I6nhzhNO3W_NhiKINmNd2WBo"
        "Oh8XespWbENTA3soKaFNwCLerFjryH6mD5yGvuGAlSaUiXKlcYq8iHTXoLVVicyTQgvx_M"
        "taUY4AfsYU5kEIfA.mp4/?v-acctoken=abc";
    opaque.final_url =
        "https://cdn.test/remote_control.php?file=lJnLXOgzcoqsxmvYGb4Xy90x_7cS"
        "6M7xTChOURKTfBZUB6vFBhpsD8tyqyiHp9I8cYiDuywtFEVRaomjc62xJ4CbFsjZfpk2xe"
        "VWdb3sXN2KPb1J3kWqUOXFIyxLZ5X8rkIG0kcCLkCNwpnamtGCETTPOxBR6vaa.mp4"
        "&acctoken=abc";
    opaque.content_type = "video/mp4";
    assert(resolve_download_filename(opaque, "Some Title | Extra") ==
           "Some Title - Extra.mp4");
    // ...and with no title the resolver falls through to the final-URL name
    // (script extension replaced from the video MIME type).
    assert(resolve_download_filename(opaque) == "remote_control.mp4");

    // 5. Existing fallback still yields a safe name.
    FilenameInput fallback;
    fallback.content_type = "application/octet-stream";
    assert(resolve_download_filename(fallback) == "download.bin");

    // A script extension never survives a video/audio MIME type.
    FilenameInput script;
    script.final_url = "https://cdn.test/remote_control.php?file=4687.mp4";
    script.content_type = "video/mp4";
    assert(resolve_download_filename(script) == "4687.mp4");
    FilenameInput script_plain;
    script_plain.final_url = "https://cdn.test/watch.php";
    script_plain.content_type = "video/mp4";
    assert(resolve_download_filename(script_plain) == "watch.mp4");
    // Non-media MIME keeps a genuine script name.
    FilenameInput php;
    php.final_url = "https://cdn.test/page.php";
    php.content_type = "text/html";
    assert(resolve_download_filename(php) == "page.php");

    // User-chosen ("preferred") names are returned verbatim (via safe name).
    FilenameInput chosen;
    chosen.preferred = "Keep My Name.mp4";
    chosen.content_type = "video/mp4";
    assert(resolve_download_filename(chosen) == "Keep My Name.mp4");

    std::cout << "ok\n";
}
"""


class NativeDownloadFilenameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-download-filename-",
            dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "download_filename_fixture.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "download_filename_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++20", "-O0", "-I", str(ROOT / "native"),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360, cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_shared_filename_precedence(self):
        run = subprocess.run(
            [str(self.exe)], capture_output=True, text=True, timeout=15,
            cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_all_three_paths_use_the_same_resolver(self):
        text = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        # Preview and preparation each resolve once bare (a human server
        # name wins outright) and once title-aware for opaque-token servers.
        self.assertGreaterEqual(text.count("resolve_download_filename(names)"), 2)
        self.assertIn(
            "resolve_download_filename(names, captured.tab_title)", text)
        self.assertGreaterEqual(
            text.count("resolve_download_filename(names, utf8("), 2)
        # Capture, Add URL preview and preparation all build a FilenameInput;
        # the refresh-offer path adds a fourth resolver site.
        self.assertGreaterEqual(text.count("link_parity::FilenameInput names;"), 3)
        # The legacy Python-reference helper is not used for downloads anymore.
        self.assertNotIn("link_parity::resolve_filename(names)", text)


if __name__ == "__main__":
    unittest.main()
