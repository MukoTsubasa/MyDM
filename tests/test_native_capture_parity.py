"""Portable, isolated tests for the opt-in C++ capture helpers (no app/host install)."""

import json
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
from app.capture import normalize_capture  # noqa: E402 - canonical live contract

CPP = r"""
#include "capture_parity.h"
#include <cassert>
#include <iostream>
#include <string>
using namespace capture_parity;

int main() {
    auto parse = [](const std::string& s) {
        Json j;
        assert(JsonParser(s).parse(j));
        return j;
    };
    Json headers = parse(R"({"Cookie":"secret","Authorization":"bearer secret",
      "Proxy-Authorization":"secret","Accept-Encoding":"gzip","X-MyDM-Extension":"browser",
      "Referer":"https://example.org/page","User-Agent":["browser","device"],
      "Accept":"one\r\nX-Evil: injected","sec-fetch-mode":"navigate"})");
    auto kept = safe_headers(&headers);
    assert(kept.size() == 3);
    assert(kept.at("user-agent") == "browser, device");
    assert(!kept.count("accept") && !kept.count("cookie"));
    std::string replay = replay_headers(kept, "https://example.org/ignored", "a=b");
    assert(replay.find("Cookie: a=b\r\n") != std::string::npos);
    assert(replay.find("secret") == std::string::npos);
    assert(replay.find("ignored") == std::string::npos);
    assert(replay_headers({}, "https://example.org/", "bad\r\nInjected: yes")
           .find("Cookie:") == std::string::npos);
    assert(replay_headers({}, "https://example.org/\r\nX-Evil: yes", "")
           .find("X-Evil") == std::string::npos);
    assert(filename("../bad\\name:?.mp4") == ".._bad_name__.mp4");
    assert(filename("..").empty());
    assert(!http_url("https://user:password@public.example/file").size());
    assert(!http_url("https://example.org\\@127.0.0.1/").size());
    assert(!http_url("http://example.org:0/").size());
    assert(!http_url("http://example.org:\r\nBad: x/").size());
    assert(http_url("HTTPS://example.org/movie.mp4") == "HTTPS://example.org/movie.mp4");
    assert(!public_probe_target("http://localhost/file", {"8.8.8.8"}));
    assert(!public_probe_target("http://127.0.0.1/file", {"8.8.8.8"}));
    assert(!public_probe_target("http://127.1/file", {"8.8.8.8"}));
    assert(!public_probe_target("http://[::1]/file", {"8.8.8.8"}));
    assert(!public_probe_target("http://example.org/file", {}));
    for (const char* address : {"127.0.0.1", "10.0.0.1", "169.254.169.254",
                               "172.16.0.1", "192.168.1.1", "100.64.0.1",
                               "198.18.0.1", "0.0.0.0", "::1", "fc00::1",
                               "fe80::1", "::ffff:127.0.0.1", "2001:db8::1"})
        assert(!public_probe_target("https://example.org/file", {address}));
    assert(public_probe_target("https://example.org/file", {"8.8.8.8", "1.1.1.1"}));
    assert(public_probe_target("https://example.org/file", {"2606:4700:4700::1111"}));
    // IPv6 literals: public global-unicast accepted; loopback/mapped blocked.
    assert(validate_public_target("https://[2606:4700:4700::1111]/file",
                                  {"2606:4700:4700::1111"}) == NetworkReject::none);
    assert(validate_public_target("https://[2606:4700:4700::1111]/file",
                                  {"2606:4700:4700:0:0:0:0:1111"}) == NetworkReject::none);
    assert(validate_public_target("http://[::1]:8080/file", {"::1"}) ==
           NetworkReject::non_public_dns);
    assert(validate_public_target("http://[::]:80/file", {"::"}) ==
           NetworkReject::non_public_dns);
    assert(validate_public_target("http://[fe80::1]/file", {"fe80::1"}) ==
           NetworkReject::non_public_dns);
    assert(validate_public_target("http://[2606:4700:4700::1111]/file",
                                  {"8.8.8.8"}) ==
           NetworkReject::dns_address_mismatch);
    assert(validate_public_target("http://[2606:4700:4700::1111]/file",
                                  {"2606:4700:4700::2222"}) ==
           NetworkReject::dns_address_mismatch);
    assert(!public_probe_target("http://[::1]/file", {"::1"}));
    assert(!public_probe_target("https://example.org/file", {"8.8.8.8", "127.0.0.1"}));
    assert(!public_probe_target("file:///etc/passwd", {"8.8.8.8"}));
    assert(probe_response_size(206, "bytes 0-0/2048", "1") == 2048);
    assert(probe_response_size(200, "", "1024") == 1024);
    assert(probe_response_size(206, "bytes */2048", "1") == 0);
    assert(probe_response_size(302, "bytes 0-0/2048", "2048") == 0);
    assert(probe_response_size(200, "", "999999999999999999999999") == 0);
    assert(probe_request_headers().find("bytes=0-0") != std::string::npos);
    // Manifest bodies are classified by prefix, independent of URL/MIME.
    assert(manifest_body_kind("#EXTM3U\n#EXTINF:4,") == ManifestBodyKind::hls);
    assert(manifest_body_kind("<?xml version=\"1.0\"?>\n<MPD>") == ManifestBodyKind::dash);
    assert(manifest_body_kind("  \xEF\xBB\xBF<MPD xmlns=\"x\">") == ManifestBodyKind::dash);
    assert(manifest_body_kind("<html><body>") == ManifestBodyKind::none);
    assert(manifest_body_kind("") == ManifestBodyKind::none);
    // Signed-link hint: bounded freshness, stable keys, never future/zero.
    const long long ttl = kSignedLinkHintTtlSeconds;
    assert(ttl > 0);
    assert(signed_hint_fresh(1000, 1000 + ttl));
    assert(signed_hint_fresh(1000, 1000));
    assert(!signed_hint_fresh(1000, 1000 + ttl + 1)); // expired
    assert(!signed_hint_fresh(0, 5000));              // never captured
    assert(!signed_hint_fresh(5000, 1000));           // future (clock skew)
    assert(signed_hint_key(7) == "capture_final_url_7");
    assert(signed_hint_time_key(7) == "capture_final_url_time_7");
    assert(probe_request_headers().find("Cookie") == std::string::npos);
    assert(probe_request_headers().find("Referer") == std::string::npos);
    assert(capture_ack("7", "42", "a.mp4") ==
           R"({"id":7,"ok":true,"taskId":"42","filename":"a.mp4"})");
    Capture same;
    same.capture_id = "retry-1";
    same.url = "https://example.org/file?token=first";
    assert(same_capture(same.url, same));
    assert(!same_capture("https://example.org/file?token=second", same));
    same.capture_id.clear();
    assert(!same_capture(same.url, same));
    Json task = parse(R"({"id":5,"filename":"safe.bin","status":"queued",
       "url":"https://example.org/?token=secret","cookies":"secret",
       "path":"C:\\private\\download","headers":"secret"})");
    std::string status = public_status({task});
    assert(status.find("safe.bin") != std::string::npos);
    assert(status.find("secret") == std::string::npos);
    assert(status.find("private") == std::string::npos);
    std::string line;
    while (std::getline(std::cin, line)) {
        Json input;
        if (!JsonParser(line).parse(input)) return 2;
        Capture c;
        std::string error;
        if (!normalize_capture(input, c, error)) {
            std::cout << "{\"error\":" << json_quote(error) << "}\n";
            continue;
        }
        std::cout << "{\"captureId\":" << json_quote(c.capture_id)
                  << ",\"method\":" << json_quote(c.method)
                  << ",\"url\":" << json_quote(c.url)
                   << ",\"finalUrl\":" << json_quote(c.final_url)
                  << ",\"sourceUrl\":" << json_quote(c.source_url)
                  << ",\"referer\":" << json_quote(c.referer)
                  << ",\"filename\":" << json_quote(c.filename)
                  << ",\"mimeType\":" << json_quote(c.mime_type)
                  << ",\"tabTitle\":" << json_quote(c.tab_title)
                  << ",\"resourceType\":" << json_quote(c.resource_type)
                  << ",\"manifestBody\":" << json_quote(c.manifest_body)
                  << ",\"fileSize\":" << (c.has_file_size ? std::to_string(c.file_size) : "null")
                  << ",\"status\":" << (c.has_status ? std::to_string(c.status) : "null")
                  << ",\"observed\":" << (c.observed ? "true" : "false")
                  << ",\"manual\":" << (c.manual ? "true" : "false")
                  << ",\"requestHeaders\":{";
        bool first_key = true;
        for (const auto& [key, v] : c.request_headers) {
            if (!first_key) std::cout << ',';
            first_key = false;
            std::cout << json_quote(key) << ':' << json_quote(v);
        }
        std::cout << "}}\n";
    }
}
"""


class NativeCaptureParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        zig = shutil.which("zig")
        if not zig:
            raise unittest.SkipTest("zig C++ compiler not installed")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-capture-parity-", dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "capture_fixture.cpp"
        source.write_text(CPP, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "capture_fixture.exe"
        try:
            run = subprocess.run(
                [zig, "c++", "-std=c++17", "-O0", "-I", str(ROOT / "native"),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360, cwd=cls.temp.name,
            )
            if run.returncode:
                raise AssertionError(run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def call_fixture(self, *items):
        run = subprocess.run(
            [str(self.exe)], input="".join(json.dumps(item) + "\n" for item in items),
            capture_output=True, text=True, timeout=15, cwd=self.temp.name,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        return [json.loads(line) for line in run.stdout.splitlines()]

    def test_cpp_safety_assertions(self):
        self.assertEqual(self.call_fixture(), [])

    def test_canonical_capture_subset_and_aliases(self):
        cases = [
            {"captureId": "retry-001", "url": "https://example.org/a.mp4",
             "tabUrl": "https://example.org/page", "method": "patch",
             "fileSize": "987.8", "status": 206, "observed": True,
             "mimeType": "video/mp4", "resourceType": "media",
             "requestHeaders": {"User-Agent": "Firefox", "Cookie": "hidden"}},
            {"data": {"finalUrl": "HTTP://example.org/b", "capture_id": "legacy",
                      "original_url": "https://example.org/old",
                      "source_url": "https://example.org/source",
                      "page_url": "https://example.org/page",
                      "tab_title": "Movie", "mime": "application/octet-stream",
                      "file_size": -5, "manual": True,
                      "filename": "safe.bin", "manifestBody": "#EXTM3U\n#EXTINF:5"}},
            {"url": "https://example.org/file", "status": "nan",
             "manifestBody": "other #EXTM3U", "cookies": "sensitive"},
            {"url": "file:///tmp/a"},
        ]
        replies = self.call_fixture(*cases)
        for item, got in zip(cases[:-1], replies[:-1]):
            canonical = normalize_capture(item)
            for key in ("captureId", "method", "url", "sourceUrl", "referer",
                        "filename", "mimeType", "tabTitle", "resourceType",
                        "manifestBody", "fileSize", "status", "observed", "manual"):
                # Native keeps the durable pre-redirect URL as the job URL;
                # the Python reference still prefers finalUrl there.
                fields = item.get("data", item)
                if key == "url" and ("original_url" in fields or "originalUrl" in fields):
                    self.assertEqual(got["url"], "https://example.org/old")
                    continue
                self.assertEqual(got[key], canonical[key], key)
            self.assertEqual(
                got["requestHeaders"],
                {key.lower(): value for key, value in canonical["requestHeaders"].items()
                 if key.lower() != "accept-encoding"},
            )
        self.assertEqual(replies[-1], {"error": "invalid url"})

    def test_credentials_and_idempotency_are_not_echoed(self):
        reply, = self.call_fixture({
            "url": "https://example.org/file?signature=topsecret",
            "captureId": "retry-1", "cookies": "session=topsecret",
            "requestHeaders": {"Authorization": "Bearer topsecret"},
        })
        self.assertNotIn("topsecret", json.dumps(reply["requestHeaders"]))
        self.assertNotIn("cookies", reply)
        self.assertEqual(reply["captureId"], "retry-1")


    def test_job_url_is_durable_origin_and_final_url_is_only_a_hint(self):
        reply, = self.call_fixture({
            "captureId": "kvs-1",
            "url": "https://vcdn1.site.test/remote_control.php?time=1&file=4687.mp4",
            "originalUrl": "https://www.site.test/get_file/1/hash/4687/4687.mp4/",
            "finalUrl": "https://vcdn1.site.test/remote_control.php?time=1&file=4687.mp4",
            "tabUrl": "https://www.site.test/watch/4687",
        })
        self.assertEqual(reply["url"],
                         "https://www.site.test/get_file/1/hash/4687/4687.mp4/")
        self.assertEqual(reply["finalUrl"],
                         "https://vcdn1.site.test/remote_control.php?time=1&file=4687.mp4")

    def test_capture_enqueue_persists_durable_url_and_final_as_metadata(self):
        text = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        self.assertIn("out.final_url = wide(captured.final_url);", text)
        self.assertIn("row.url = capture.url;", text)
        self.assertIn("capture_parity::signed_hint_key(id)", text)
        self.assertIn("capture_parity::signed_hint_time_key(id)", text)
        # The final URL is metadata only, never used as the stored job URL.
        self.assertNotIn("row.url = capture.final_url", text)
        enqueue = text[text.index("std::string enqueue_capture("):
                       text.index("std::string native_message(")]
        self.assertIn("find_capture(capture.capture_id, capture.url)", enqueue)
        self.assertIn("store.add_capture(row, capture.capture_id", enqueue)

    def test_hint_is_bounded_and_never_bypasses_provenance(self):
        text = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        begin = text.index("void run_download(App* app")
        run = text[begin:text.index("void download(App* app", begin)]
        # Fresh hint tried first, then exactly one durable re-resolve, then the
        # existing browser-assisted refresh.
        self.assertIn("fresh_signed_hint(db, id, profile.link_lifetime_ms)", run)
        self.assertIn("run_download_once(app, id, stop, hint)", run)
        self.assertIn("refreshable_error(row)", run)
        self.assertIn("clear_signed_hint(db, id)", run)
        self.assertEqual(run.count("refresh_expired_link("), 1)
        self.assertEqual(run.count("run_download_once("), 3)
        # The override is URL-only: provenance/route gates are untouched.
        once = text[text.index("void run_download_once(App* app"):
                    text.index("void prepare_transfer_metadata(",
                               text.index("void run_download_once(App* app"))]
        self.assertIn("if (!url_override.empty()) row.url = url_override;", once)
        for forbidden in ("row.origin =", "allow_private_manual = true",
                          "allow_private_validation_skip = true"):
            self.assertNotIn(forbidden, once.split("url_override")[1][:400])

    def test_signed_hint_ttl_and_keys(self):
        text = (ROOT / "native" / "capture_parity.h").read_text(encoding="utf-8")
        self.assertIn("kSignedLinkHintTtlSeconds", text)
        self.assertIn('return "capture_final_url_" + std::to_string(id);', text)
        self.assertIn('"capture_final_url_time_"', text)
        self.assertIn("signed_hint_fresh", text)


if __name__ == "__main__":
    unittest.main()
