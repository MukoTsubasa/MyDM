"""Portable C++ harness for the opt-in native link-parity helpers.

Compiles only link_parity.h, not the Win32 application; no downloads, state,
installer, or release artifacts are touched.
"""

import base64
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.linkrefresh import discover_links, fingerprint, rank_links  # noqa: E402
from core.utils import resolve_filename  # noqa: E402

HARNESS = r"""
#include "link_parity.h"
#include <iostream>
#include <sstream>
#include <string>
#include <vector>
using namespace link_parity;
std::string hex_decode(const std::string& value) {
    std::string out;
    for (size_t i = 0; i + 1 < value.size(); i += 2)
        out += char(std::stoi(value.substr(i, 2), nullptr, 16));
    return out;
}
std::string hex_encode(const std::string& value) {
    const char* digits = "0123456789abcdef";
    std::string out;
    for (unsigned char byte : value) {
        out += digits[byte >> 4];
        out += digits[byte & 15];
    }
    return out;
}
int main() {
    std::string line;
    while (std::getline(std::cin, line)) {
        std::vector<std::string> fields;
        std::stringstream stream(line);
        std::string field;
        while (std::getline(stream, field, '\t'))
            fields.push_back(hex_decode(field));
        fields.resize(8);
        std::string result;
        if (fields[0] == "name") {
            result = resolve_filename({fields[1], fields[2], fields[3],
                                       fields[4], fields[5], fields[6]});
        } else if (fields[0] == "cd") {
            result = content_disposition_filename(fields[1]);
        } else if (fields[0] == "sanitize") {
            result = safe_filename(fields[1]);
        } else if (fields[0] == "urlname") {
            result = filename_from_url(fields[1]);
        } else if (fields[0] == "safeurl") {
            result = safe_http_url(fields[1]) ? "1" : "0";
        } else if (fields[0] == "mime") {
            result = mime_extension(fields[1]);
        } else if (fields[0] == "magic") {
            result = magic_extension(fields[1]);
        } else if (fields[0] == "token") {
            result = decode_token(fields[1]);
        } else if (fields[0] == "fingerprint") {
            result = fingerprint(fields[1]);
        } else if (fields[0] == "same") {
            result = same_resource_candidate(fields[1], fields[2]) ? "1" : "0";
        } else if (fields[0] == "links" || fields[0] == "rank") {
            auto links = discover_links(fields[1], fields[2]);
            if (fields[0] == "rank") links = rank_links(links, fields[3]);
            for (auto& link : links) {
                result += link.source + "|" + std::to_string(link.quality) +
                          "|" + link.url + "\n";
            }
        } else if (fields[0] == "resume") {
            Representation old{fields[1], fields[2],
                               std::stoull(fields[3].empty() ? "0" : fields[3])};
            Representation next{fields[4], fields[5],
                                std::stoull(fields[6].empty() ? "0" : fields[6])};
            auto decision = resume_decision(old, next, fields[7] == "1");
            result = decision == ResumeDecision::Resume ? "resume" :
                     decision == ResumeDecision::NoPartial ? "new" : "restart";
        }
        std::cout << hex_encode(result) << std::endl;
    }
}
"""


class NativeLinkParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("zig")
        if not compiler:
            raise unittest.SkipTest("zig C++ compiler is not installed")
        cls.tmp = tempfile.TemporaryDirectory(prefix="mydm-link-parity-")
        source = pathlib.Path(cls.tmp.name, "harness.cpp")
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.tmp.name, "harness.exe")
        try:
            subprocess.run(
                [compiler, "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
                 "-I", str(ROOT / "native"),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, check=True, timeout=180,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            cls.tmp.cleanup()
            raise AssertionError(f"C++ link-parity harness failed to compile: {exc}\n"
                                 f"{getattr(exc, 'stderr', '')}") from exc

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def cpp(self, command, *args):
        fields = (command, *args)
        payload = "\t".join(
            value.encode("utf-8").hex() if isinstance(value, str) else value.hex()
            for value in fields
        )
        process = subprocess.run([str(self.exe)], input=payload + "\n",
                                 capture_output=True, text=True, timeout=10, check=True)
        return bytes.fromhex(process.stdout.strip()).decode("utf-8")

    def test_rfc8187_charset_language_and_quoted_fields(self):
        examples = [
            ('attachment; filename="fallback.zip"; '
             "filename*=UTF-8'en'%E6%97%A5%E6%9C%AC%E8%AA%9E%20archive.zip",
             "日本語 archive.zip"),
            ("inline; filename*=ISO-8859-1''caf%E9.pdf", "café.pdf"),
            ("attachment; filename*=UTF-8''plain.txt", "plain.txt"),
            ('attachment; filename="semi;colon\\"quote.pdf"', 'semi;colon_quote.pdf'),
            ('attachment; FILENAME="report.pdf"; FILENAME*=UTF-8\'\'r%C3%A9sum%C3%A9.pdf',
             "résumé.pdf"),
            ('attachment; filename="backup.txt"; filename*=UTF-8\'\'%FF.pdf',
             "backup.txt"),
            ('attachment; filename="backup.txt"; filename*=X-UNKNOWN\'\'%41.pdf',
             "backup.txt"),
            ("attachment; filename*=UTF-8''%2e%2e%2fsecret.pdf", "secret.pdf"),
            ('attachment; filename="file%20name.txt"', "file name.txt"),
        ]
        for header, expected in examples:
            with self.subTest(header=header):
                self.assertEqual(self.cpp("cd", header), expected)
        self.assertEqual(self.cpp("cd", 'attachment; filename="unterminated'), "")
        self.assertEqual(self.cpp("cd", "attachment; filename*=UTF-8''%Q2"), "")
        self.assertEqual(self.cpp("cd", 'attachment; filename*="UTF-8\'\'good%20name.txt"'),
                         "good name.txt")
        self.assertEqual(self.cpp("cd", "attachment; filename*=UTF-8''%00evil.txt"),
                         "_evil.txt")
        for malformed in ["attachment; filename=", "attachment; filename*=",
                          "attachment; filename*=UTF-8''%",
                          "attachment; filename*=UTF-8''%E2%82",
                          "attachment; filename=\"bad\" trailing; filename=good.txt"]:
            with self.subTest(malformed=malformed):
                self.assertIn(self.cpp("cd", malformed), ("", "good.txt"))

    def test_filename_precedence_and_live_python_fixtures(self):
        fixtures = [
            dict(content_disposition="attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf",
                 final_url="https://cdn.test/redirected", original_url="https://site.test/original",
                 content_type="application/pdf"),
            dict(final_url="https://cdn.test/a%20file", original_url="https://site.test/old.pdf",
                 content_type="application/pdf"),
            dict(final_url="https://cdn.test/", original_url="https://site.test/report.csv",
                 content_type="text/plain"),
            dict(final_url="https://cdn.test/", original_url="https://site.test/",
                 content_type="image/jpeg"),
            dict(final_url="https://cdn.test/a.tar.gz?token=123",
                 original_url="https://site.test/old", content_type="application/zip"),
        ]
        for item in fixtures:
            with self.subTest(item=item):
                self.assertEqual(self.cpp("name", item.get("content_disposition", ""),
                                          item.get("final_url", ""),
                                          item.get("original_url", ""),
                                          item.get("content_type", ""), "", ""),
                                 resolve_filename(**item))
        self.assertEqual(self.cpp("name", "", "https://a.test/ignored.exe", "",
                                  "text/plain", "my pick", ""), "my pick")
        self.assertEqual(self.cpp("name", "", "", "", "", "", b"%PDF-1.7"), "download.pdf")
        self.assertEqual(self.cpp("name", "", "", "", "application/zip", "",
                                  b"%PDF-1.7"), "download.zip")
        self.assertEqual(self.cpp("urlname", "https://site.test/file%2fsecret.mp4?x=1"),
                         "secret.mp4")
        self.assertEqual(self.cpp("urlname", "https://site.test?next=/false.mp4"), "")
        self.assertEqual(self.cpp("name", "", "https://site.test?next=/false.mp4",
                                  "https://site.test/real.pdf", "", "", ""), "real.pdf")

    def test_magic_and_mime_tables(self):
        for data, extension in [
            (b"PK\x03\x04", ".zip"), (b"\x1f\x8b", ".gz"),
            (b"\x89PNG\r\n\x1a\n", ".png"), (b"GIF89a", ".gif"),
            (b"Rar!\x1a\x07", ".rar"), (b"MZ", ".exe"),
            (b"\0\0\0\x14ftypisom", ".mp4"),
            (b"RIFF\x00\x00\x00\x00WAVE", ".wav"),
            (b"\x00\x00\x00\x00", ""),
        ]:
            with self.subTest(data=data):
                self.assertEqual(self.cpp("magic", data), extension)
        self.assertEqual(self.cpp("mime", " Video/X-Matroska ; charset=UTF-8"), ".mkv")
        self.assertEqual(self.cpp("mime", "application/unknown"), "")

    def test_sanitization_and_device_traversal(self):
        fixtures = [
            (r"..\..\secret.txt", "secret.txt"),
            ("%252e%252e%252fsecret.txt", "secret.txt"),
            ("CON.txt", "_CON.txt"), ("lpt9.tar.gz", "_lpt9.tar.gz"),
            ("COM0.txt", "COM0.txt"), ("NUL", "_NUL"),
            ("folder/%2e%2e", "download"), ("a\u202eevil.exe", "a_evil.exe"),
            ("n\u2066ame.txt", "n_ame.txt"), ("ＦＩＬＥ．ｔｘｔ", "FILE.txt"),
            ("pic.jpg:payload", "pic.jpg_payload"),
            (" a   b. ", "a b"),
            (b"\xffbad", "_bad"),
        ]
        for unsafe, expected in fixtures:
            with self.subTest(unsafe=unsafe):
                self.assertEqual(self.cpp("sanitize", unsafe), expected)
        self.assertEqual(self.cpp("sanitize", "a" * 500), "a" * 180)
        self.assertEqual(self.cpp("sanitize", "界" * 300), "界" * 180)
        self.assertEqual(self.cpp("sanitize", "CON." + "a" * 300),
                         "_CON." + "a" * 175)

    def test_url_safety(self):
        for url in [
            "https://cdn.test/video.mp4?acctoken=abc%3D",
            "http://127.0.0.1:8080/media", "https://[::1]:443/path",
            "https://[2001:db8::1]/asset", "https://[1:2:3:4:5:6:7:8]/asset",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.cpp("safeurl", url), "1")
        for url in [
            "file:///tmp/a", "javascript:alert(1)", "//cdn.test/video",
            "https://user:password@cdn.test/a", "https://cdn.test\\@evil.test/a",
            "https://cdn.test/a\r\nX-Injected: 1", "https://cdn.test/a%zz",
            "https://cdn.test/a%0d%0aX-Injected", "https://cdn.test/a%00secret",
            "https://cdn.test:0/a", "https://cdn.test:99999/a",
            "https:///file.mp4", "http://bad host/video.mp4", "https://cdn.test/" + "a" * 4100,
            "https://[::::]/a", "https://[12345::1]/a",
            "https://[1:2:3:4:5:6:7:8:9]/a",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.cpp("safeurl", url), "0")

    def test_token_and_fingerprint(self):
        token = base64.urlsafe_b64encode(
            b"abc123deadbeef|1795055994|1455000|site.test|1||signature"
        ).decode().rstrip("=")
        url = "https://cdn.test/remote_control.php?x=1&acctoken=" + token
        self.assertEqual(self.cpp("token", url), "abc123deadbeef")
        self.assertEqual(self.cpp("fingerprint", url), fingerprint(url))
        for url in ["https://cdn.test/video.mp4?foo=1",
                    "https://cdn.test/video.m3u8/segment",
                    "https://cdn.test/get_file/asset?id=1"]:
            with self.subTest(url=url):
                self.assertEqual(self.cpp("fingerprint", url), fingerprint(url))
        for url in ["https://cdn.test/a?notacctoken=" + token,
                    "https://cdn.test/a?acctoken=%ZZ", "https://cdn.test/a?acctoken=!!!"]:
            self.assertEqual(self.cpp("token", url), "")
        self.assertEqual(self.cpp("token", "https://a/?acctoken=" + token + "#fragment"),
                         "abc123deadbeef")

    def test_refresh_same_resource_ignores_signed_query(self):
        durable = "https://cdn.test/get_file/1/hash/4687/4687.mp4"
        fresh = "https://cdn2.test/get_file/2/other/4687/4687.mp4?token=new"
        other = "https://cdn2.test/get_file/2/other/9999/9999.mp4?token=new"
        self.assertEqual(self.cpp("same", durable, durable), "1")
        self.assertEqual(self.cpp("same", durable, fresh), "1")
        self.assertEqual(self.cpp("same", durable, other), "0")

    def test_thumbnail_never_fingerprints_as_its_video(self):
        # The extension bug that let a poster overwrite a video: trimming at
        # the first ".mp4" made "IMG_3188.MP4.png" identical to the media.
        video = ("https://cdn.test/storage/media/IMG_3188-mjRHftpY.MP4"
                 "?token=abc&ex=1")
        thumb = "https://static.cdn.test/thumbs/IMG_3188-mjRHftpY.MP4.png"
        self.assertEqual(self.cpp("fingerprint", video), "IMG_3188-mjRHftpY")
        self.assertNotEqual(self.cpp("fingerprint", thumb),
                            self.cpp("fingerprint", video))
        self.assertEqual(self.cpp("same", video, thumb), "0")

    def test_discovery_dedup_and_ranking(self):
        page = """
            video_url: 'https://cdn.test/default?acctoken=YWJj',
            video_alt_url2: "https://cdn.test/hd.mp4?acctoken=aGR8MTIz",
            <a href="https://cdn.test/tag.mp4?a=1&amp;b=2">download</a>
            <video src="https://cdn.test/default?acctoken=YWJj"></video>
            https://cdn.test/bare.webm,
            <a href="javascript:alert(1)">bad</a>
            <a href="https://user@cdn.test/unsafe.mp4">bad</a>
            <a href="https://cdn.test/non-media">not a media link</a>
        """
        result = self.cpp("links", page, "https://site.test/page")
        rows = [line.split("|", 2) for line in result.splitlines()]
        self.assertEqual([r[0] for r in rows],
                         ["video_url", "video_alt_url2", "tag", "bare"])
        self.assertEqual(rows[2][2], "https://cdn.test/tag.mp4?a=1&b=2")
        self.assertEqual(len(rows), len({row[2] for row in rows}))
        ranked = self.cpp("rank", page, "https://site.test/page", "hd").splitlines()
        self.assertIn("video_alt_url2|2|", ranked[0])
        # Fixtures whose URLs have no escaped HTML agree with live Python.
        clean = ("video_url: 'https://cdn.test/one.mp4' "
                 "<a href=\"https://cdn.test/two.webm\">x</a>")
        python_links = discover_links(clean, "https://site.test/page")
        cpp_links = self.cpp("links", clean).splitlines()
        self.assertEqual(cpp_links, [f"{x['source']}|{x['quality']}|{x['url']}"
                                     for x in python_links])
        self.assertEqual(self.cpp("rank", clean, "", "two").splitlines(),
                         [f"{x['source']}|{x['quality']}|{x['url']}"
                          for x in rank_links(python_links, "two")])
        self.assertEqual(self.cpp("links", '<a href="file:///private/a.mp4">x</a>'), "")
        self.assertEqual(self.cpp("links", "video_url='https:\\/\\/cdn.test\\/a.mp4'"),
                         "video_url|0|https://cdn.test/a.mp4\n")

    def test_resume_requires_same_validator_and_known_length(self):
        def decision(old_etag="", old_lm="", old_size="100", new_etag="",
                     new_lm="", new_size="100", partial="1"):
            return self.cpp("resume", old_etag, old_lm, old_size,
                            new_etag, new_lm, new_size, partial)

        self.assertEqual(decision('"v1"', new_etag='"v1"'), "resume")
        self.assertEqual(decision(old_lm="Tue, 15 Dec 2026 12:00:00 GMT",
                                  new_lm="Tue, 15 Dec 2026 12:00:00 GMT"), "resume")
        for params in [
            dict(old_etag='"v1"', new_etag='"v2"'),
            dict(old_etag='"v1"', new_etag=""),
            dict(old_etag="", new_etag='"v1"'),
            dict(old_etag='W/"v1"', new_etag='W/"v1"'),
            dict(old_etag='"v1"', new_etag='"v1"', new_size="200"),
            dict(old_etag='"v1"', new_etag='"v1"', new_size="0"),
            dict(old_etag='"v1"', new_etag='"v1"', old_size="0"),
            dict(old_lm="Tue", new_lm="Wed"),
            dict(old_lm="Tue", new_lm=""),
            dict(old_etag='"v1"', new_etag="", old_lm="Tue", new_lm="Tue"),
            dict(),
        ]:
            with self.subTest(params=params):
                self.assertEqual(decision(**params), "restart")
        self.assertEqual(decision(partial="0"), "new")


if __name__ == "__main__":
    unittest.main()
