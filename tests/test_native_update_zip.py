"""ZIP extraction + detached-mode planning tests for native/zip_extract.h.

Compiles a C++ harness including only zip_extract.h with zig and drives
it against zipfile-produced fixtures in temp dirs. No -lz is linked and
none is needed: production DEFLATE now runs through the header's own
native RFC 1951 inflate decoder, which IS the default decompress
callback (harness mode cb="2" selects it via use_default_decompress).
The harness also carries a TEST-ONLY inflate for the injectable
DecompressCallback seam (cb="1", kept to prove the seam still works);
cb="0" disables the default explicitly and must fail closed with
decompress_unavailable. A `rawinflate` harness mode exercises
zip_extract::inflate_raw() directly on zlib-produced raw streams.
Nothing here touches the installed Beta, the installer,
native/main.cpp or native/build.ps1.
"""

import os
import pathlib
import random
import shutil
import struct
import subprocess
import tempfile
import unittest
import warnings
import zipfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Test-only inflate for the DecompressCallback seam (puff-style,
# LSB-first bit reader, canonical Huffman). Kept inside the test
# harness string to exercise the injection seam; production DEFLATE
# is zip_extract.h's own native inflate (the default callback).
HARNESS = r"""
#include "zip_extract.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

using namespace zip_extract;

namespace {
struct BitReader {
    const unsigned char* data = nullptr;
    size_t size = 0;
    size_t bitpos = 0;
    int bit() {
        size_t byte = bitpos / 8;
        if (byte >= size) return -1;
        int v = (data[byte] >> (bitpos % 8)) & 1;
        ++bitpos;
        return v;
    }
    int bits(int n) {
        int v = 0;
        for (int i = 0; i < n; ++i) {
            int b = bit();
            if (b < 0) return -1;
            v |= b << i;
        }
        return v;
    }
};
struct Huffman {
    uint16_t counts[16] = {};
    uint16_t symbols[320] = {};
};
bool build_huff(const uint8_t* lengths, int n, Huffman& h) {
    for (int i = 0; i < 16; ++i) h.counts[i] = 0;
    for (int i = 0; i < n; ++i) {
        if (lengths[i] > 15) return false;
        ++h.counts[lengths[i]];
    }
    if (h.counts[0] == uint16_t(n)) return false; // no codes at all
    // Reject over-subscribed codes.
    int left = 1;
    for (int len = 1; len <= 15; ++len) {
        left <<= 1;
        left -= h.counts[len];
        if (left < 0) return false;
    }
    uint16_t offs[16] = {};
    for (int len = 1; len < 15; ++len)
        offs[len + 1] = uint16_t(offs[len] + h.counts[len]);
    for (int i = 0; i < n; ++i)
        if (lengths[i] != 0) h.symbols[offs[lengths[i]]++] = uint16_t(i);
    return true;
}
int decode_huff(BitReader& br, const Huffman& h) {
    int code = 0, first = 0, index = 0;
    for (int len = 1; len <= 15; ++len) {
        int b = br.bit();
        if (b < 0) return -1;
        code |= b;
        int count = h.counts[len];
        if (code - first < count) return h.symbols[index + (code - first)];
        index += count;
        first = (first + count) << 1;
        code <<= 1;
    }
    return -1;
}
bool inflate_all(const std::vector<unsigned char>& in,
                 std::vector<unsigned char>& out) {
    static const int kLenBase[29] = {3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,
                                     31,35,43,51,59,67,83,99,115,131,163,
                                     195,227,258};
    static const int kLenExtra[29] = {0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,
                                      3,3,3,3,4,4,4,4,5,5,5,5,0};
    static const int kDistBase[30] = {1,2,3,4,5,7,9,13,17,25,33,49,65,97,
                                      129,193,257,385,513,769,1025,1537,
                                      2049,3073,4097,6145,8193,12289,16385,
                                      24577};
    static const int kDistExtra[30] = {0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,
                                       7,7,8,8,9,9,10,10,11,11,12,12,13,13};
    BitReader br{in.data(), in.size(), 0};
    bool final_block = false;
    while (!final_block) {
        int bfinal = br.bits(1);
        int btype = br.bits(2);
        if (bfinal < 0 || btype < 0) return false;
        final_block = bfinal != 0;
        if (btype == 0) {
            br.bitpos = (br.bitpos + 7) / 8 * 8;
            int len = br.bits(8) | (br.bits(8) << 8);
            int nlen = br.bits(8) | (br.bits(8) << 8);
            if (len < 0 || nlen < 0 || (len ^ nlen) != 0xFFFF) return false;
            for (int i = 0; i < len; ++i) {
                int v = br.bits(8);
                if (v < 0) return false;
                out.push_back(static_cast<unsigned char>(v));
            }
            continue;
        }
        Huffman lit, dist;
        uint8_t litlen[288];
        uint8_t distlen[32];
        if (btype == 1) {
            for (int i = 0; i < 288; ++i)
                litlen[i] = uint8_t(i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8);
            for (int i = 0; i < 32; ++i) distlen[i] = 5;
            if (!build_huff(litlen, 288, lit) || !build_huff(distlen, 32, dist))
                return false;
        } else if (btype == 2) {
            int hlit = br.bits(5), hdist = br.bits(5), hclen = br.bits(4);
            if (hlit < 0 || hdist < 0 || hclen < 0) return false;
            hlit += 257; hdist += 1; hclen += 4;
            static const int kOrder[19] = {16,17,18,0,8,7,9,6,10,5,11,4,
                                           12,3,13,2,14,1,15};
            uint8_t clen[19] = {};
            for (int i = 0; i < hclen; ++i) {
                int v = br.bits(3);
                if (v < 0) return false;
                clen[kOrder[i]] = uint8_t(v);
            }
            Huffman ch;
            if (!build_huff(clen, 19, ch)) return false;
            uint8_t lens[320] = {};
            int total = hlit + hdist;
            for (int i = 0; i < total;) {
                int sym = decode_huff(br, ch);
                if (sym < 0) return false;
                if (sym < 16) { lens[i++] = uint8_t(sym); continue; }
                int prev = i > 0 ? lens[i - 1] : 0;
                int rep = 0;
                if (sym == 16) {
                    int v = br.bits(2);
                    if (v < 0 || i == 0) return false;
                    rep = 3 + v;
                } else if (sym == 17) {
                    int v = br.bits(3);
                    if (v < 0) return false;
                    rep = 3 + v; prev = 0;
                } else {
                    int v = br.bits(7);
                    if (v < 0) return false;
                    rep = 11 + v; prev = 0;
                }
                if (i + rep > total) return false;
                while (rep--) lens[i++] = uint8_t(prev);
            }
            if (!build_huff(lens, hlit, lit)) return false;
            // A single distance code of length 0 is legal-ish when the
            // block uses no distances; build_huff rejects "no codes"
            // so tolerate that one shape with a dummy 1-bit code.
            if (!build_huff(lens + hlit, hdist, dist)) {
                if (hdist != 1 || lens[hlit] != 0) return false;
                uint8_t one[1] = {1};
                Huffman dummy;
                if (!build_huff(one, 1, dummy)) return false;
                dist = dummy;
            }
        } else {
            return false;
        }
        for (;;) {
            int sym = decode_huff(br, lit);
            if (sym < 0) return false;
            if (sym < 256) { out.push_back(static_cast<unsigned char>(sym)); continue; }
            if (sym == 256) break;
            int idx = sym - 257;
            if (idx >= 29) return false;
            int extra = br.bits(kLenExtra[idx]);
            if (extra < 0) return false;
            int length = kLenBase[idx] + extra;
            int dsym = decode_huff(br, dist);
            if (dsym < 0 || dsym >= 30) return false;
            int dextra = br.bits(kDistExtra[dsym]);
            if (dextra < 0) return false;
            int distv = kDistBase[dsym] + dextra;
            if (distv > int(out.size())) return false;
            for (int i = 0; i < length; ++i)
                out.push_back(out[out.size() - size_t(distv)]);
        }
    }
    return true;
}
bool test_inflate_cb(void*, const std::vector<unsigned char>& compressed,
                     std::vector<unsigned char>& out) {
    return inflate_all(compressed, out);
}
ZipLimits make_limits(const char* per, const char* total) {
    ZipLimits l;
    l.max_per_file_uncompressed = std::strtoull(per, nullptr, 10);
    l.max_total_uncompressed = std::strtoull(total, nullptr, 10);
    return l;
}
ExtractOptions make_opts(const char* per, const char* total, const char* cb) {
    ExtractOptions o;
    o.limits = make_limits(per, total);
    // cb=1: test-only injected callback. cb=2: production default
    // (zip_extract native inflate). cb=0: explicitly no decompressor.
    if (std::string(cb) == "1") o.decompress = &test_inflate_cb;
    o.use_default_decompress = std::string(cb) == "2";
    return o;
}
std::wstring wide_arg(const char* s) { return utf8_to_wide_lenient(s); }
} // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode(argv[1]);
    if (mode == "list" && argc == 5) {
        ZipListing l = list_zip(wide_arg(argv[2]), make_limits(argv[3], argv[4]));
        std::cout << "ok=" << (l.ok ? 1 : 0) << " reason=" << to_string(l.reason)
                  << " entries=" << l.entries.size()
                  << " entry=" << l.entry << "\n";
        for (const ZipEntry& e : l.entries) {
            char crcbuf[16];
            std::snprintf(crcbuf, sizeof(crcbuf), "%08x", e.crc32);
            std::cout << "entry name=" << e.name << " method=" << e.method
                      << " comp=" << e.compressed_size
                      << " uncomp=" << e.uncompressed_size
                      << " crc=" << crcbuf << " dir=" << (e.is_dir ? 1 : 0)
                      << "\n";
        }
        return 0;
    }
    if (mode == "extract" && argc == 7) {
        ExtractResult r = extract_zip(wide_arg(argv[2]), wide_arg(argv[3]),
                                        make_opts(argv[4], argv[5], argv[6]));
        std::cout << "ok=" << (r.ok ? 1 : 0) << " reason=" << to_string(r.reason)
                  << " entry=" << r.entry << " files=" << r.files_written
                  << " dirs=" << r.dirs_created
                  << " bytes=" << r.bytes_written << "\n";
        return 0;
    }
    if (mode == "payload" && argc == 8) {
        ZipEntry sel;
        ExtractResult r = extract_payload_to_file(
            wide_arg(argv[2]), argv[3], wide_arg(argv[4]),
            make_opts(argv[5], argv[6], argv[7]), sel);
        std::cout << "ok=" << (r.ok ? 1 : 0) << " reason=" << to_string(r.reason)
                  << " entry=" << r.entry << " selected=" << sel.name
                  << " method=" << sel.method << "\n";
        return 0;
    }
    if (mode == "defaultcb" && argc == 2) {
        DecompressCallback cb = default_decompress_callback();
        std::cout << "default=" << (cb != nullptr ? 1 : 0)
                  << " is_native=" << (cb == &native_inflate_callback ? 1 : 0)
                  << "\n";
        return 0;
    }
    if (mode == "rawinflate" && argc == 5) {
        // rawinflate <input> <output> <max_output>
        detail::FileReader reader;
        if (!reader.open(wide_arg(argv[2]))) {
            std::cout << "ok=0 bytes=0 crc=00000000 io=1\n";
            return 0;
        }
        std::vector<unsigned char> in(size_t(reader.size));
        if (!in.empty() && !reader.read_at(0, in.data(), in.size())) {
            std::cout << "ok=0 bytes=0 crc=00000000 io=1\n";
            return 0;
        }
        std::vector<unsigned char> out;
        std::uint64_t cap = std::strtoull(argv[4], nullptr, 10);
        bool ok = inflate_raw(in.data(), in.size(), out, cap);
        char crcbuf[16];
        std::snprintf(crcbuf, sizeof(crcbuf), "%08x",
                      crc32_of(out.data(), out.size()));
        std::cout << "ok=" << (ok ? 1 : 0) << " bytes=" << out.size()
                  << " crc=" << crcbuf << "\n";
        if (ok) {
            std::ofstream fout(wide_arg(argv[3]).c_str(),
                               std::ios::binary | std::ios::trunc);
            fout.write(reinterpret_cast<const char*>(out.data()),
                       std::streamsize(out.size()));
        }
        return 0;
    }
    if (mode == "detached" && argc >= 6) {
        // detached <backups_done> <sha256> <payload> -- <tokens...>
        if (std::string(argv[5]) != "--") return 2;
        std::vector<std::string> toks;
        for (int i = 6; i < argc; ++i) toks.emplace_back(argv[i]);
        DetachedArgs a = parse_detached_argv(toks);
        std::cout << "parse_ok=" << (a.ok ? 1 : 0)
                  << " reason=" << to_string(a.reason)
                  << " flag=" << a.failed_flag << " pid=" << a.pid << "\n";
        DetachedPlanInput in;
        in.args = a;
        in.expected_staged_sha256 = argv[3];
        in.payload_exe_basename = argv[4];
        in.backups_already_done_by_parent = std::string(argv[2]) == "1";
        DetachedPlan p = build_detached_plan(in);
        std::cout << "plan_ok=" << (p.allowed ? 1 : 0)
                  << " reason=" << to_string(p.reason) << " steps=";
        for (size_t i = 0; i < p.steps.size(); ++i) {
            if (i) std::cout << ",";
            std::cout << to_string(p.steps[i].kind) << ":"
                      << p.steps[i].target;
        }
        std::cout << "\n";
        return 0;
    }
    return 2;
}
"""

EXE_PAYLOAD = b"MZ-fake-MyDM-exe-payload-" + bytes(range(256)) * 8
README = b"MyDM update notes\n" * 40
BIGISH = (b"abcdefgh" * 5000) + bytes(range(256)) * 40  # deflate-friendly
STORED = zipfile.ZIP_STORED
DEFLATED = zipfile.ZIP_DEFLATED


def build_zip(path, entries):
    """entries: list of (name, data, compression). Duplicates allowed."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(path, "w") as zf:
            for name, data, comp in entries:
                zf.writestr(name, data, compress_type=comp)
    return pathlib.Path(path).read_bytes()


def patch(bytes_data, offset, fmt, value):
    buf = bytearray(bytes_data)
    struct.pack_into(fmt, buf, offset, value)
    return bytes(buf)


def central_offset(data):
    return data.index(b"PK\x01\x02")


def eocd_offset(data):
    return data.index(b"PK\x05\x06")


def raw_deflate(data, level=9):
    comp = zlib.compressobj(level, zlib.DEFLATED, -15)
    return comp.compress(data) + comp.flush()


def first_block_type(raw):
    return (raw[0] >> 1) & 3


class BitWriter:
    """LSB-first packer; Huffman codes are emitted MSB-first."""

    def __init__(self):
        self.bits = []

    def put_bits(self, value, count):  # LSB-first (header/extra fields)
        for i in range(count):
            self.bits.append((value >> i) & 1)

    def put_code(self, code, lengths_len):  # Huffman code, MSB first
        for i in range(lengths_len - 1, -1, -1):
            self.bits.append((code >> i) & 1)

    def bytes(self):
        out = bytearray((len(self.bits) + 7) // 8)
        for i, bit in enumerate(self.bits):
            if bit:
                out[i >> 3] |= 1 << (i & 7)
        return bytes(out)


def fixed_codes():
    """Canonical fixed literal/length + distance codes per RFC 1951."""
    lit_lengths = [8] * 144 + [9] * 112 + [7] * 24 + [8] * 8
    dist_lengths = [5] * 32

    def canonical(lengths):
        codes = {}
        next_code = {}
        max_len = max(lengths)
        bl_count = [0] * (max_len + 1)
        for length in lengths:
            if length:
                bl_count[length] += 1
        code = 0
        for bits in range(1, max_len + 1):
            code = (code + bl_count[bits - 1]) << 1
            next_code[bits] = code
        for sym, length in enumerate(lengths):
            if length:
                codes[sym] = (next_code[length], length)
                next_code[length] += 1
        return codes

    return canonical(lit_lengths), canonical(dist_lengths)


def fixed_stream(ops):
    """Hand-build a final fixed-Huffman block from literal/match ops.

    ops: ("lit", byte) | ("match", length_sym, dist_sym, dist_extra_bits)
    """
    lit, dist = fixed_codes()
    w = BitWriter()
    w.put_bits(1, 1)  # BFINAL
    w.put_bits(1, 2)  # BTYPE=fixed
    for op in ops:
        if op[0] == "lit":
            code, length = lit[op[1]]
            w.put_code(code, length)
        else:
            _, len_sym, len_extra_val, len_extra_bits, \
                dist_sym, dist_extra_val, dist_extra_bits = op
            code, length = lit[len_sym]
            w.put_code(code, length)
            if len_extra_bits:
                w.put_bits(len_extra_val, len_extra_bits)
            code, length = dist[dist_sym]
            w.put_code(code, length)
            if dist_extra_bits:
                w.put_bits(dist_extra_val, dist_extra_bits)
    code, length = lit[256]
    w.put_code(code, length)
    return w.bytes()


@unittest.skipUnless(shutil.which("zig") and os.name == "nt",
                     "zig C++ compiler + Windows are required")
class NativeUpdateZipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-zip-")
        cls.addClassCleanup(cls.temp.cleanup)
        base = pathlib.Path(cls.temp.name)
        src = base / "harness.cpp"
        cls.exe = base / "harness.exe"
        src.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I", str(ROOT / "native"),
             str(src), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=300, check=False)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        cls.big = str(1 << 30)

    def run_harness(self, *args):
        result = subprocess.run(
            [str(self.exe), *[str(a) for a in args]],
            capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def case_dir(self):
        td = tempfile.TemporaryDirectory(prefix="mydm-zip-case-")
        self.addCleanup(td.cleanup)
        return pathlib.Path(td.name)

    def listing(self, path, per=None, total=None):
        return self.run_harness(
            "list", path, self.big if per is None else per,
            self.big if total is None else total)

    def extract(self, path, dest, per=None, total=None, cb="0"):
        return self.run_harness(
            "extract", path, dest, self.big if per is None else per,
            self.big if total is None else total, cb)

    def raw_inflate(self, root, raw, cap=1 << 30):
        src = root / "stream.deflate"
        src.write_bytes(raw)
        dest = root / "stream.out"
        out = self.run_harness("rawinflate", src, dest, cap)
        produced = dest.read_bytes() if dest.exists() else None
        return out, produced

    # -- stored / deflated happy paths ----------------------------------

    def test_stored_listing_and_extract_byte_exact_no_callback(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED),
                      ("docs/", b"", STORED),
                      ("docs/readme.txt", README, STORED)])
        out = self.listing(z)
        self.assertIn("ok=1 reason=none entries=3", out)
        self.assertIn("entry name=MyDM.exe method=0", out)
        self.assertIn("entry name=docs/readme.txt method=0", out)
        dest = root / "out"
        out = self.extract(z, dest, cb="0")
        self.assertIn("ok=1 reason=none", out)
        self.assertIn("files=2", out)
        self.assertEqual((dest / "MyDM.exe").read_bytes(), EXE_PAYLOAD)
        self.assertEqual((dest / "docs" / "readme.txt").read_bytes(), README)
        self.assertTrue((dest / "docs").is_dir())

    def test_deflated_extract_byte_exact_via_callback(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", BIGISH, DEFLATED),
                      ("readme.txt", README, DEFLATED)])
        out = self.listing(z)
        self.assertIn("ok=1 reason=none entries=2", out)
        self.assertIn("entry name=MyDM.exe method=8", out)
        dest = root / "out"
        out = self.extract(z, dest, cb="1")
        self.assertIn("ok=1 reason=none", out)
        self.assertEqual((dest / "MyDM.exe").read_bytes(), BIGISH)
        self.assertEqual((dest / "readme.txt").read_bytes(), README)

    def test_deflated_without_callback_fails_closed(self):
        # cb="0" explicitly disables the default decompressor
        # (use_default_decompress=false): with no callback configured
        # extraction must fail closed. The production default itself is
        # covered by the native-inflate tests below (cb="2").
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", BIGISH, DEFLATED)])
        dest = root / "out"
        out = self.extract(z, dest, cb="0")
        self.assertIn("ok=0 reason=decompress_unavailable", out)
        self.assertFalse((dest / "MyDM.exe").exists())

    # -- native (production-default) inflate ------------------------------

    def test_default_callback_is_native_inflate(self):
        out = self.run_harness("defaultcb")
        self.assertIn("default=1", out)
        self.assertIn("is_native=1", out)

    def test_native_inflate_dynamic_huffman_byte_exact(self):
        root = self.case_dir()
        rng = random.Random(1234)
        words = [b"alpha", b"beta", b"gamma", b"MyDM", b"update",
                 b"payload", b"0123456789", b"the-fast-browser"]
        data = b" ".join(rng.choice(words) for _ in range(30000))
        raw = raw_deflate(data, level=9)
        self.assertEqual(first_block_type(raw), 2,
                         "fixture must use a dynamic-Huffman first block")
        out, produced = self.raw_inflate(root, raw)
        self.assertIn("ok=1", out)
        self.assertEqual(produced, data)

    def test_native_inflate_fixed_and_stored_blocks(self):
        root = self.case_dir()
        small = b"Hello, DEFLATE world! fixed block please."
        raw = raw_deflate(small, level=6)
        self.assertEqual(first_block_type(raw), 1,
                         "fixture must use a fixed-Huffman first block")
        out, produced = self.raw_inflate(root, raw)
        self.assertIn("ok=1", out)
        self.assertEqual(produced, small)

        rng = random.Random(99)
        blob = bytes(rng.randrange(256) for _ in range(5000))
        raw0 = raw_deflate(blob, level=0)
        self.assertEqual(first_block_type(raw0), 0,
                         "level 0 must emit stored blocks")
        out, produced = self.raw_inflate(root, raw0)
        self.assertIn("ok=1", out)
        self.assertEqual(produced, blob)

    def test_native_inflate_window_backrefs_and_overlap(self):
        root = self.case_dir()
        # Overlapping copy: distance 4, length 258 repeatedly.
        data = b"abcd" * 50000
        out, produced = self.raw_inflate(root, raw_deflate(data, level=9))
        self.assertIn("ok=1", out)
        self.assertEqual(produced, data)
        # Far repeats forcing matches near the 32 KiB window edge.
        rng = random.Random(7)
        head = bytes(rng.randrange(256) for _ in range(40000))
        data2 = head + head[:9000] + head + b"tail"
        out, produced = self.raw_inflate(root, raw_deflate(data2, level=9))
        self.assertIn("ok=1", out)
        self.assertEqual(produced, data2)
        # Hand-built overlapping match: 'A' then len-258/dist-1 match.
        raw = fixed_stream([
            ("lit", 65),
            ("match", 285, 0, 0, 0, 0, 0),  # len 258, dist 1
        ])
        out, produced = self.raw_inflate(root, raw)
        self.assertIn("ok=1", out)
        self.assertEqual(produced, b"A" * 259)

    def test_native_inflate_empty_and_tiny(self):
        root = self.case_dir()
        for data in (b"", b"x", b"\x00", b"\xff" * 17, b"a"):
            out, produced = self.raw_inflate(root, raw_deflate(data))
            self.assertIn("ok=1", out, data)
            self.assertEqual(produced, data)

    def test_native_inflate_rejects_corrupt_streams(self):
        root = self.case_dir()
        good = raw_deflate(b"corruption target " * 500, level=9)
        cases = {
            "truncated": good[:-3],
            "trailing_garbage": good + b"X",
            "reserved_btype": b"\x07\x00",
            "empty_input": b"",
            # Distance 7 with only 1 byte produced (fixed block).
            "distance_beyond_output": fixed_stream([
                ("lit", 65),
                ("match", 257, 0, 0, 5, 0, 1),  # len 3, dist sym5 extra1 -> 7
            ]),
            # Stored block with NLEN != ~LEN.
            "bad_stored_nlen": b"\x01\x05\x00\x00\x00abcde",
        }
        # Oversubscribed code-length code in a dynamic header: three
        # 1-bit code-length codes (Kraft sum 3/2 > 1).
        w = BitWriter()
        w.put_bits(1, 1)   # BFINAL
        w.put_bits(2, 2)   # BTYPE=dynamic
        w.put_bits(0, 5)   # HLIT=257
        w.put_bits(0, 5)   # HDIST=1
        w.put_bits(0, 4)   # HCLEN=4 -> order symbols 16,17,18,0
        w.put_bits(1, 3)   # sym16 len 1
        w.put_bits(1, 3)   # sym17 len 1
        w.put_bits(1, 3)   # sym18 len 1
        cases["oversubscribed_clen"] = w.bytes()
        for name, raw in cases.items():
            with self.subTest(case=name):
                out, produced = self.raw_inflate(root, raw)
                self.assertIn("ok=0", out, name)
                self.assertIsNone(produced, name)

    def test_native_inflate_output_cap_enforced(self):
        root = self.case_dir()
        data = b"cap me please " * 2000
        raw = raw_deflate(data, level=9)
        out, produced = self.raw_inflate(root, raw, cap=100)
        self.assertIn("ok=0", out)
        self.assertIsNone(produced)
        # Exactly at the cap is fine.
        out, produced = self.raw_inflate(root, raw, cap=len(data))
        self.assertIn("ok=1", out)
        self.assertEqual(produced, data)

    def test_native_inflate_zip_extract_and_payload_default(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", BIGISH, DEFLATED),
                      ("readme.txt", README, DEFLATED)])
        dest = root / "out"
        out = self.extract(z, dest, cb="2")  # production default
        self.assertIn("ok=1 reason=none", out)
        self.assertEqual((dest / "MyDM.exe").read_bytes(), BIGISH)
        self.assertEqual((dest / "readme.txt").read_bytes(), README)

        dest2 = root / "payload.exe"
        out = self.run_harness("payload", z, "MyDM.exe", dest2,
                               self.big, self.big, "2")
        self.assertIn("ok=1 reason=none", out)
        self.assertEqual(dest2.read_bytes(), BIGISH)

    def test_native_inflate_zip_corrupt_data_fails_closed(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", BIGISH, DEFLATED)])
        with zipfile.ZipFile(z) as zf:
            info = zf.getinfo("MyDM.exe")
            off = info.header_offset
            name_len, extra_len = struct.unpack_from("<HH", raw, off + 26)
            data_off = off + 30 + name_len + extra_len
            comp_len = info.compress_size
        buf = bytearray(raw)
        buf[data_off + comp_len // 2] ^= 0xFF
        z.write_bytes(bytes(buf))
        dest = root / "out"
        out = self.extract(z, dest, cb="2")
        self.assertIn("ok=0", out)
        self.assertTrue(
            any(r in out for r in ("reason=decompress_failed",
                                   "reason=crc_mismatch",
                                   "reason=size_mismatch")), out)
        self.assertFalse((dest / "MyDM.exe").exists())

    def test_native_inflate_declared_size_smaller_rejected(self):
        # Declared uncompressed size (local+central patched to 10) is
        # far below what the valid stream produces: native inflate is
        # capped at the declared size and must fail, not allocate.
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = bytearray(build_zip(z, [("MyDM.exe", BIGISH, DEFLATED)]))
        struct.pack_into("<I", raw, central_offset(raw) + 24, 10)
        struct.pack_into("<I", raw, 22, 10)  # local uncomp
        z.write_bytes(bytes(raw))
        dest = root / "out"
        out = self.extract(z, dest, cb="2")
        self.assertIn("ok=0 reason=decompress_failed", out)
        self.assertFalse((dest / "MyDM.exe").exists())

    def test_empty_zip_lists_and_extracts_to_nothing(self):
        root = self.case_dir()
        z = root / "empty.zip"
        build_zip(z, [])
        out = self.listing(z)
        self.assertIn("ok=1 reason=none entries=0", out)
        out = self.extract(z, root / "out", cb="0")
        self.assertIn("ok=1 reason=none", out)
        self.assertIn("files=0", out)

    # -- payload selection ----------------------------------------------

    def test_payload_selection_root_and_payload_dir_forms(self):
        root = self.case_dir()
        z_root = root / "root.zip"
        build_zip(z_root, [("MyDM.exe", EXE_PAYLOAD, STORED),
                           ("MyDMHost.exe", b"host", STORED),
                           ("readme.txt", README, STORED)])
        dest = root / "payload.exe"
        out = self.run_harness("payload", z_root, "MyDM.exe", dest,
                               self.big, self.big, "0")
        self.assertIn("ok=1 reason=none", out)
        self.assertIn("selected=MyDM.exe", out)
        self.assertEqual(dest.read_bytes(), EXE_PAYLOAD)

        z_pay = root / "payloaddir.zip"
        build_zip(z_pay, [("payload/MyDM.exe", BIGISH, DEFLATED),
                          ("payload/readme.txt", README, DEFLATED)])
        dest2 = root / "payload2.exe"
        out = self.run_harness("payload", z_pay, "MyDM.exe", dest2,
                               self.big, self.big, "1")
        self.assertIn("ok=1 reason=none", out)
        self.assertIn("selected=payload/MyDM.exe", out)
        self.assertEqual(dest2.read_bytes(), BIGISH)

    def test_payload_selection_case_insensitive_basename(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("BIN/mydm.EXE", EXE_PAYLOAD, STORED)])
        dest = root / "p.exe"
        out = self.run_harness("payload", z, "MyDM.exe", dest,
                               self.big, self.big, "0")
        self.assertIn("ok=1 reason=none", out)
        self.assertEqual(dest.read_bytes(), EXE_PAYLOAD)

    def test_payload_missing_ambiguous_and_invalid_name(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("a/MyDM.exe", EXE_PAYLOAD, STORED),
                      ("readme.txt", README, STORED)])
        out = self.run_harness("payload", z, "Other.exe", root / "p.exe",
                               self.big, self.big, "0")
        self.assertIn("ok=0 reason=payload_not_found", out)

        z2 = root / "amb.zip"
        build_zip(z2, [("a/MyDM.exe", EXE_PAYLOAD, STORED),
                       ("b/MyDM.exe", EXE_PAYLOAD, STORED)])
        out = self.run_harness("payload", z2, "MyDM.exe", root / "p.exe",
                               self.big, self.big, "0")
        self.assertIn("ok=0 reason=payload_ambiguous", out)

        for bad in ("../MyDM.exe", "my dm.exe", "MyDM.dll", "MyDM", ""):
            out = self.run_harness("payload", z, bad, root / "p.exe",
                                   self.big, self.big, "0")
            self.assertIn("ok=0 reason=payload_invalid_name", out, bad)

    # -- entry-name safety ----------------------------------------------

    def test_traversal_and_unsafe_names_rejected(self):
        root = self.case_dir()
        bad_names = [
            "../evil.txt",
            "a/../../evil.txt",
            "/absolute.txt",
            "C:/evil.txt",
            "C:\\evil.txt",
            "a\\b.txt",          # backslash trick (rejected, not normalized)
            "a//b.txt",
            "./dot.txt",
            "a/./b.txt",
            "CON.txt",
            "trailingdot./x.txt",
            "//unc/share.txt",
        ]
        for i, name in enumerate(bad_names):
            z = root / f"bad{i}.zip"
            if "\\" in name:
                # zipfile normalizes '\' to '/' on write; patch the
                # stored name bytes back (same length) in local+central.
                forward = name.replace("\\", "/")
                build_zip(z, [(forward, b"x", STORED)])
                z.write_bytes(z.read_bytes().replace(
                    forward.encode(), name.encode()))
            else:
                build_zip(z, [(name, b"x", STORED)])
            out = self.listing(z)
            self.assertIn("ok=0 reason=unsafe_path", out, name)
            # Nothing may be written outside (or inside) the dest dir.
            dest = root / f"out{i}"
            out = self.extract(z, dest, cb="0")
            self.assertIn("reason=unsafe_path", out, name)
            self.assertFalse((root / "evil.txt").exists())

    def test_duplicate_entries_rejected_case_insensitive(self):
        root = self.case_dir()
        z = root / "dup.zip"
        build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED),
                      ("mydm.EXE", b"other", STORED)])
        out = self.listing(z)
        self.assertIn("ok=0 reason=duplicate_entry", out)

    def test_file_vs_child_conflict_rejected(self):
        root = self.case_dir()
        z = root / "conf.zip"
        build_zip(z, [("payload", b"file", STORED),
                      ("payload/MyDM.exe", EXE_PAYLOAD, STORED)])
        out = self.listing(z)
        self.assertIn("ok=0 reason=duplicate_entry", out)

    # -- corruption / structural rejections ------------------------------

    def test_crc_corrupt_stored_byte_flip_detected(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        data = bytearray(z.read_bytes())
        flip_at = data.index(EXE_PAYLOAD[:32])
        data[flip_at] ^= 0xFF
        z.write_bytes(bytes(data))
        # Listing is structural only and still succeeds...
        out = self.listing(z)
        self.assertIn("ok=1 reason=none", out)
        # ...extraction verifies CRC32 and cleans the partial file.
        dest = root / "out"
        out = self.extract(z, dest, cb="0")
        self.assertIn("ok=0 reason=crc_mismatch", out)
        self.assertFalse((dest / "MyDM.exe").exists())

    def test_multi_disk_eocd_rejected(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        raw = patch(raw, eocd_offset(raw) + 4, "<H", 1)  # disk number
        z.write_bytes(raw)
        out = self.listing(z)
        self.assertIn("ok=0 reason=multi_disk", out)

    def test_zip64_saturated_eocd_rejected_explicitly(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        raw = patch(raw, eocd_offset(raw) + 10, "<H", 0xFFFF)  # total entries
        z.write_bytes(raw)
        out = self.listing(z)
        self.assertIn("ok=0 reason=zip64_unsupported", out)

    def test_zip64_saturated_entry_size_rejected(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        raw = patch(raw, central_offset(raw) + 20, "<I", 0xFFFFFFFF)
        z.write_bytes(raw)
        out = self.listing(z)
        self.assertIn("ok=0 reason=zip64_unsupported", out)

    def test_encrypted_flag_rejected(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        raw = patch(raw, central_offset(raw) + 8, "<H", 0x0001)
        z.write_bytes(raw)
        out = self.listing(z)
        self.assertIn("ok=0 reason=encrypted_entry", out)

    def test_unsupported_method_listed_but_extract_rejected(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = bytearray(build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)]))
        struct.pack_into("<H", raw, central_offset(raw) + 10, 99)
        struct.pack_into("<H", raw, 8, 99)  # local method
        z.write_bytes(bytes(raw))
        out = self.listing(z)
        self.assertIn("ok=1 reason=none", out)
        self.assertIn("entry name=MyDM.exe method=99", out)
        out = self.extract(z, root / "out", cb="1")
        self.assertIn("ok=0 reason=unsupported_method", out)

    def test_appended_garbage_no_eocd(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        z.write_bytes(raw + b"GARBAGE-TAIL")
        out = self.listing(z)
        self.assertIn("ok=0 reason=eocd_not_found", out)

    def test_truncated_archive_rejected(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        z.write_bytes(raw[:40])  # header + partial data, no EOCD tail
        out = self.listing(z)
        self.assertIn("ok=0", out)
        self.assertNotIn("reason=none", out)

    # -- bomb limits ------------------------------------------------------

    def test_per_file_bomb_limit(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", b"x" * 1000, STORED)])
        out = self.listing(z, per=100, total=100000)
        self.assertIn("ok=0 reason=bomb_per_file", out)

    def test_total_bomb_limit(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("a.bin", b"x" * 600, STORED),
                      ("b.bin", b"y" * 600, STORED)])
        out = self.listing(z, per=1000, total=1000)
        self.assertIn("ok=0 reason=bomb_total", out)

    def test_oversized_declared_sizes_with_default_limits(self):
        # Patch declared comp/uncomp to 10 MB in local+central with a
        # small real payload: data runs past EOF (bomb limits are
        # generous here, so the bounds check is what fires).
        root = self.case_dir()
        z = root / "pkg.zip"
        raw = bytearray(build_zip(z, [("MyDM.exe", b"0123456789", STORED)]))
        struct.pack_into("<I", raw, central_offset(raw) + 20, 10_000_000)
        struct.pack_into("<I", raw, central_offset(raw) + 24, 10_000_000)
        struct.pack_into("<I", raw, 18, 10_000_000)  # local comp
        struct.pack_into("<I", raw, 22, 10_000_000)  # local uncomp
        z.write_bytes(bytes(raw))
        out = self.listing(z)
        self.assertIn("ok=0 reason=data_beyond_archive", out)
        # With a tight per-file limit the bomb check fires first.
        out = self.listing(z, per=100, total=100000)
        self.assertIn("ok=0 reason=bomb_per_file", out)

    def test_zero_limits_invalid(self):
        root = self.case_dir()
        z = root / "pkg.zip"
        build_zip(z, [("MyDM.exe", EXE_PAYLOAD, STORED)])
        out = self.listing(z, per=0, total=self.big)
        self.assertIn("ok=0 reason=invalid_limits", out)

    # -- detached-mode argv + plan ----------------------------------------

    SHA = "a" * 64
    GOOD_TOKENS = [
        "--pid", "4242",
        "--staged", r"C:\staging\MyDM-1.1.0.zip",
        "--target", r"C:\Program Files\MyDM\MyDM.exe",
        "--backup-exe", r"C:\backups\MyDM-backup.exe",
        "--backup-db", r"C:\backups\MyDM-backup.sqlite3.bak",
        "--health-db", r"C:\staging\updater-health.sqlite3",
    ]

    def detached(self, backups, sha, payload, tokens):
        return self.run_harness(
            "detached", backups, sha, payload, "--", *tokens)

    def test_detached_valid_argv_and_step_order(self):
        out = self.detached("1", self.SHA, "MyDM.exe", self.GOOD_TOKENS)
        self.assertIn("parse_ok=1 reason=none", out)
        self.assertIn("pid=4242", out)
        self.assertIn("plan_ok=1 reason=none", out)
        self.assertIn(
            "steps=wait_for_pid_exit:4242,"
            r"verify_staged_hash:C:\staging\MyDM-1.1.0.zip,"
            r"require_parent_backups:C:\backups\MyDM-backup.exe,"
            "extract_payload_exe:MyDM.exe,"
            r"rename_into_place:C:\Program Files\MyDM\MyDM.exe,"
            r"health_self_test:C:\staging\updater-health.sqlite3,"
            r"rollback_on_failure:C:\backups\MyDM-backup.sqlite3.bak",
            out)

    def test_detached_rejections(self):
        cases = [
            # missing --pid entirely
            ("missing_required", "--pid",
             [t for t in self.GOOD_TOKENS if t not in ("--pid", "4242")]),
            # duplicate --pid
            ("duplicate_flag", "--pid",
             ["--pid", "1", "--pid", "2"] + self.GOOD_TOKENS[2:]),
            # unknown flag
            ("unknown_flag", "--bogus", self.GOOD_TOKENS + ["--bogus", "x"]),
            # value swallowed by the next flag
            ("missing_value", "--pid",
             ["--pid"] + self.GOOD_TOKENS[2:]),
            # valueless at end of argv
            ("missing_value", "--health-db", self.GOOD_TOKENS[:-1]),
            # bad pids
            ("invalid_pid", "--pid",
             ["--pid", "0"] + self.GOOD_TOKENS[2:]),
            ("invalid_pid", "--pid",
             ["--pid", "abc"] + self.GOOD_TOKENS[2:]),
            ("invalid_pid", "--pid",
             ["--pid", "-1"] + self.GOOD_TOKENS[2:]),
            ("invalid_pid", "--pid",
             ["--pid", "99999999999"] + self.GOOD_TOKENS[2:]),
            # staged aliases target (case/slash-insensitive collision)
            ("path_collision", "--target",
             ["--pid", "4242", "--staged", r"c:\program files/mydm/MyDM.exe",
              "--target", r"C:\Program Files\MyDM\MyDM.exe",
              "--backup-exe", r"C:\backups\b.exe",
              "--backup-db", r"C:\backups\b.db",
              "--health-db", r"C:\staging\h.db"]),
            # traversal inside a hand-off path
            ("invalid_path", "--staged",
             ["--pid", "4242", "--staged", r"C:\staging\..\evil.zip",
              "--target", r"C:\Program Files\MyDM\MyDM.exe",
              "--backup-exe", r"C:\backups\b.exe",
              "--backup-db", r"C:\backups\b.db",
              "--health-db", r"C:\staging\h.db"]),
            # target is not an .exe
            ("invalid_path", "--target",
             ["--pid", "4242", "--staged", r"C:\staging\p.zip",
              "--target", r"C:\Program Files\MyDM\MyDM.bin",
              "--backup-exe", r"C:\backups\b.exe",
              "--backup-db", r"C:\backups\b.db",
              "--health-db", r"C:\staging\h.db"]),
        ]
        for reason, flag, tokens in cases:
            with self.subTest(reason=reason, flag=flag):
                out = self.detached("1", self.SHA, "MyDM.exe", tokens)
                self.assertIn(f"parse_ok=0 reason={reason}", out)
                self.assertIn(f"flag={flag}", out)
                self.assertIn("plan_ok=0 ", out)
                self.assertIn("steps=\n", out)  # refused plan: zero steps

    def test_detached_plan_requires_parent_backups_and_valid_facts(self):
        out = self.detached("0", self.SHA, "MyDM.exe", self.GOOD_TOKENS)
        self.assertIn("plan_ok=0 reason=backups_not_done", out)
        self.assertIn("steps=\n", out)  # refused plan: zero steps

        out = self.detached("1", "not-a-sha", "MyDM.exe", self.GOOD_TOKENS)
        self.assertIn("plan_ok=0 reason=invalid_staged_hash", out)

        out = self.detached("1", self.SHA, "../MyDM.exe", self.GOOD_TOKENS)
        self.assertIn("plan_ok=0 reason=invalid_payload_name", out)

        # Uppercase sha is normalized and accepted.
        out = self.detached("1", self.SHA.upper(), "MyDM.exe",
                            self.GOOD_TOKENS)
        self.assertIn("plan_ok=1 reason=none", out)


if __name__ == "__main__":
    unittest.main()
