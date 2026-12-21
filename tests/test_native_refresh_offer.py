"""Pure classification for a capture offered to a waiting refresh.

Compiles refresh_offer.h + refresh_swap.h with Zig (no Windows, no SQLite) and
checks every outcome, the extension alias table, the documented size
thresholds and the swap-journal recovery decision.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
NATIVE = ROOT / "native"
ZIG = shutil.which("zig") or os.environ.get("ZIG")

HARNESS = r"""
#include "refresh_offer.h"
#include "refresh_swap.h"
#include "download_tuning.h"
#include "queue_persistence.h"

#include <cstdio>
#include <string>

static int failures = 0;
static void check(bool ok, const char* name) {
    if (!ok) { std::printf("FAIL %s\n", name); ++failures; }
}

int main() {
    using namespace refresh_offer;
    JobFacts job;
    job.filename = "movie.mp4";
    job.size = 200000;
    job.done = 50000;
    CaptureFacts cap;
    cap.filename = "movie.mp4";
    cap.size = 200000;
    cap.content_type = "video/mp4";
    cap.probe_ok = true;

    auto kind = [&](const CaptureFacts& c) { return classify(job, c).kind; };
    auto reason = [&](const CaptureFacts& c) { return classify(job, c).reason; };

    check(kind(cap) == Kind::same_resource, "same resource");
    check(reason(cap) == ErrorReason::none, "same has no reason");

    CaptureFacts mirror = cap;
    mirror.filename = "mirror.mp4";
    check(kind(mirror) == Kind::size_differs,
          "name differs without verified bytes restarts");
    mirror.bytes_verified = true;
    check(kind(mirror) == Kind::name_differs, "verified mirror asks rename");

    CaptureFacts identity = mirror;
    identity.bytes_verified = false;
    identity.identity_equal = true;
    check(kind(identity) == Kind::name_differs,
          "identity match still asks about a new server name");
    identity.filename = "movie.mp4";
    check(kind(identity) == Kind::same_resource,
          "identity match with the same name adopts silently");

    CaptureFacts smaller = cap;
    smaller.size = 100000;
    check(kind(smaller) == Kind::size_differs, "different size restarts");

    CaptureFacts tiny = cap;
    tiny.size = 1000;
    check(kind(tiny) == Kind::error, "tiny is an error");
    check(reason(tiny) == ErrorReason::too_small, "tiny reason");

    CaptureFacts html = cap;
    html.content_type = "text/html; charset=utf-8";
    check(reason(html) == ErrorReason::html_response, "html reason");

    CaptureFacts extension = cap;
    extension.filename = "movie.webm";
    check(reason(extension) == ErrorReason::extension_differs, "extension reason");

    CaptureFacts class_diff = cap;
    class_diff.content_type = "image/png";
    check(reason(class_diff) == ErrorReason::media_class_differs, "class reason");

    CaptureFacts extension_class = cap;
    extension_class.filename = "movie.png";
    extension_class.content_type = "image/png";
    check(reason(extension_class) == ErrorReason::extension_differs,
          "extension is checked before class");

    CaptureFacts manifest = cap;
    manifest.filename = "movie.m3u8";
    manifest.content_type = "application/vnd.apple.mpegurl";
    check(reason(manifest) == ErrorReason::kind_differs, "kind reason");

    CaptureFacts unknown = cap;
    unknown.size = -1;
    check(reason(unknown) == ErrorReason::size_unknown, "unknown size reason");

    CaptureFacts refused = cap;
    refused.probe_ok = false;
    check(reason(refused) == ErrorReason::probe_failed, "probe failed reason");

    // Alias table: only the listed spellings are the same format.
    check(canonical_extension("jpg") == canonical_extension("jpeg"), "jpg alias");
    check(canonical_extension("htm") == canonical_extension("html"), "htm alias");
    check(canonical_extension("mpg") == canonical_extension("mpeg"), "mpg alias");
    check(canonical_extension("tif") == canonical_extension("tiff"), "tif alias");
    check(canonical_extension("mp4") != canonical_extension("mkv"), "real change");

    JobFacts image_job;
    image_job.filename = "cover.jpg";
    image_job.size = 200000;
    CaptureFacts image_cap = cap;
    image_cap.filename = "cover.jpeg";
    image_cap.content_type = "image/jpeg";
    image_cap.bytes_verified = true;
    check(classify(image_job, image_cap).kind == Kind::name_differs,
          "alias is not an extension change");

    // Documented thresholds.
    using namespace download_tuning;
    check(kRefreshMinCaptureBytes == 64 * 1024, "absolute floor");
    check(refresh_capture_too_small(kRefreshMinCaptureBytes - 1, 0), "below floor");
    check(!refresh_capture_too_small(kRefreshMinCaptureBytes, 0), "at floor");
    const long long big = 10 * 1024 * 1024;
    check(refresh_capture_too_small(big / 25, big), "4% of a large file");
    check(!refresh_capture_too_small(big / 16, big), "6% of a large file");
    check(!refresh_capture_too_small(kRefreshMinCaptureBytes, 200000),
          "fraction ignored for a small expected file");

    // Swap journal recovery.
    using namespace refresh_swap;
    check(recover(false, false) == Recovery::none, "no journal");
    check(recover(true, false) == Recovery::drop, "uncommitted replacement drops");
    check(recover(false, true) == Recovery::finish, "committed replacement finishes");
    check(recover(true, true) == Recovery::finish, "both rows finish the old one");

    // Disk guard used before a restart swap (injected free space, no volume).
    using queue_persistence::disk_guard_ok;
    check(!disk_guard_ok(1000, 1000, 1000, true), "no 5% headroom");
    check(disk_guard_ok(1050, 1050, 1000, true), "headroom on one volume");
    check(!disk_guard_ok(1050, 1000, 1000, false),
          "temp volume checked when different");
    check(disk_guard_ok(1050, 1000, 1000, true),
          "temp ignored on the same volume");

    std::printf("%d failures\n", failures);
    return failures ? 1 : 0;
}
"""


@unittest.skipUnless(ZIG, "Zig is required to execute the pure header")
class RefreshOfferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-refresh-offer-")
        folder = pathlib.Path(cls.temp.name)
        source = folder / "refresh_offer_harness.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        binary = folder / "refresh_offer_harness.exe"
        env = dict(os.environ)
        env.update(TEMP=cls.temp.name, TMP=cls.temp.name,
                   ZIG_GLOBAL_CACHE_DIR=str(folder / "zig-global"),
                   ZIG_LOCAL_CACHE_DIR=str(folder / "zig-local"))
        proc = subprocess.run(
            [ZIG, "c++", str(source), "-std=c++20", "-I", str(NATIVE),
             "-o", str(binary)],
            capture_output=True, text=True, timeout=300, env=env)
        if proc.returncode != 0:
            raise AssertionError(
                "harness build failed:\n" + proc.stdout + proc.stderr)
        cls.binary = binary

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_classification_table(self):
        proc = subprocess.run([str(self.binary)], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("0 failures", proc.stdout)


if __name__ == "__main__":
    unittest.main()
