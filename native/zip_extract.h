#pragma once

// ZIP extraction + detached-updater planning for the native updater
// (header-only; future main.cpp wiring -- NOT wired this round:
// native/main.cpp, native/build.ps1, the installer and the installed
// Beta are untouched by this header).
//
// Why this exists: updater_service.h drives feed->download->verify->
// backup->rename->health->rollback, but its manifest package is a .zip
// and the service currently renames the staged file directly (its
// header lines 30-36 document that gap; the service tests use stub-exe
// payloads, not archives). This header supplies the missing extract
// step as a pure-ish Win32 file helper plus the detached-mode plan
// data a detached updater process would execute. Integration point:
// in updater_service.h's run_update_check(), after the staged package
// passes verify_staged()/the final StagedPlan (i.e. after the
// "stage_verified_package" executor advance and before the backup
// steps prepare the rename -- concretely immediately before the
// "Rename staged file into place" MoveFileExW), call
// extract_payload_to_file() on the verified staged .zip to produce
// the exe the existing rename/health/rollback machinery then moves.
// See the integration notes at the bottom of this header.
//
// ZIP reader scope (fail-closed):
//  * Parses the End-of-Central-Directory (EOCD) record and the
//    central directory only; entry data offsets are then validated
//    against each local file header. Data descriptors (flag bit 3)
//    are tolerated: central sizes/CRC are authoritative.
//  * Rejects: multi-disk archives, ZIP64 (saturated EOCD/entry
//    fields or a ZIP64 extra field -- reported explicitly, never
//    silently widened), encrypted entries (flag bits 0/6), other
//    unsupported flag bits, unsafe entry paths (absolute, drive
//    letters/ADS colons, any backslash, ".." or "." or empty
//    segments, trailing dot/space segments, reserved DOS names,
//    control characters, symlink entries), duplicate entry names
//    (case-insensitive, plus file-vs-child path conflicts),
//    local-header signature/name/method/size mismatches, entry
//    data running past end-of-file or into/overlapping the central
//    directory or another entry's byte range.
//  * Decompression bombs: caller-set per-file and total uncompressed
//    limits (ZipLimits) are enforced against DECLARED sizes at
//    listing time, before any extraction, plus an entry-count cap,
//    an archive-size cap and a central-directory-size cap. Zero in
//    per-file/total limits is invalid_limits (no silent "unlimited").
//  * Listing rejects in this order per entry: ZIP64 fields, encryption,
//    unsupported flags, unsafe path, duplicates (after all entries),
//    declared-size bombs, stored size mismatch, then local-header /
//    bounds / overlap validation. Unknown compression methods are
//    LISTED (method is reported) but extraction rejects them.
//
// Decompression -- production choice: an in-header raw-DEFLATE
// (RFC 1951) inflate decoder is the DEFAULT decompress callback, so
// no external zlib is required or linked (in this build environment
// `zig c++ -lz` fails with "unable to find dynamic system library z"
// -- no windows zlib.h/libz in the zig install; the Windows
// Compression API / RtlDecompressBuffer do not decode raw DEFLATE).
// The decoder is streaming/bit-precise over the entry bytes with a
// 32 KiB LZ77 window (back-references validated against bytes already
// produced, overlaps allowed), handles stored, fixed-Huffman and
// dynamic-Huffman blocks, and rejects corrupt streams -- reserved
// block type, oversubscribed Huffman codes, missing end-of-block
// code, repeats past the code-length alphabet, invalid length/
// distance symbols, distances beyond produced output or the 32 KiB
// window, truncated input, trailing bytes after the final block --
// plus an output-size cap (see inflate_raw()). Extraction through
// extract_entry_to_file() caps native inflate at the entry's declared
// uncompressed size, and the caller still re-validates the exact
// output size and CRC32 afterwards, so a buggy callback cannot
// smuggle wrong bytes through. The DecompressCallback seam remains
// for tests/alternate decoders: an explicitly supplied callback
// overrides the default, and use_default_decompress=false with no
// callback fails closed with decompress_unavailable. Defining
// MYDM_ZIP_HAVE_ZLIB still compiles a libz callback
// (zlib_inflate_callback, -lz) as an alternative seam, but it is NOT
// the default and NOT required. Stored (method 0) entries never
// need a callback.
//
// Payload naming mirrored from the Python updater:
// tools/mydm_updater.py safe_extract() (lines 131-151) rejects
// absolute/traversal names; main() (lines 331-335) accepts an
// optional "payload/" directory and otherwise requires MyDM.exe at
// the extracted root; restart_app() (lines 206-209) requires
// <install_dir>/MyDM.exe. tools/build_release.py zip_tree()
// (lines 113-119) packs the GUI dir at the zip root, so MyDM.exe is
// at the root in real packages. The native helper differs in one
// stated way: select_payload_entry() matches the expected exe
// BASENAME uniquely anywhere in the entry list (root, payload/, or
// deeper), because the native flow extracts that single entry to an
// explicit destination file instead of swapping whole directories.
// Zero matches -> payload_not_found; more than one ->
// payload_ambiguous. Uniqueness is what makes basename matching safe.
//
// Detached mode mirrored from app/updater.py launch() (read, cited):
// lines 151-166 build the detached argv (--install-dir, --package,
// --version, --old-version, --pid, --sha256, --size, --log,
// --restart); lines 167-195 start it on win32 via ShellExecuteExW
// verb "runas" (SEE_MASK_NOCLOSEPROCESS) BEFORE the app closes, so a
// canceled elevation leaves the app intact. The detached process
// (tools/mydm_updater.py main(), lines 321-349) waits for --pid to
// exit, verifies the staged package, extracts it, backs up data,
// swaps the install dir, restarts and health-checks via the start
// marker, rolling back on failure. The native detached argv defined
// here (--pid/--staged/--target/--backup-exe/--backup-db/--health-db)
// is the task-specified native shape, NOT the Python flag set:
// --staged is the parent-verified package path (Python --package),
// --target is the exe to replace (Python <install_dir>/MyDM.exe).
// build_detached_plan() emits the step order as data only: wait for
// pid -> verify staged hash fact -> parent backups already done ->
// extract payload -> rename into place -> health self-test ->
// rollback on failure. It performs no wait, hash, copy, rename or
// launch itself.
//
// Link requirements for a TU including this header: none beyond the
// import libs every Win32 TU already links (kernel32) -- the default
// native inflate decoder needs no zlib. Only the optional
// MYDM_ZIP_HAVE_ZLIB seam additionally needs -lz (zlib.h + libz) and
// is not used by production wiring; see integration notes.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#ifdef MYDM_ZIP_HAVE_ZLIB
#include <zlib.h>
#endif

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

namespace zip_extract {

// ---------------------------------------------------------------------------
// Rejections / limits
// ---------------------------------------------------------------------------

enum class ZipReject {
    none,
    io_error,
    truncated_archive,
    eocd_not_found,
    multi_disk,
    zip64_unsupported,
    invalid_limits,
    archive_too_large,
    central_directory_too_large,
    central_directory_truncated,
    too_many_entries,
    bad_central_signature,
    bad_local_signature,
    local_header_mismatch,
    data_beyond_archive,
    overlapping_data,
    duplicate_entry,
    unsafe_path,
    encrypted_entry,
    unsupported_flags,
    unsupported_method,
    bomb_per_file,
    bomb_total,
    size_mismatch,
    crc_mismatch,
    decompress_unavailable,
    decompress_failed,
    payload_not_found,
    payload_ambiguous,
    payload_invalid_name,
};

inline const char* to_string(ZipReject r) {
    switch (r) {
        case ZipReject::none: return "none";
        case ZipReject::io_error: return "io_error";
        case ZipReject::truncated_archive: return "truncated_archive";
        case ZipReject::eocd_not_found: return "eocd_not_found";
        case ZipReject::multi_disk: return "multi_disk";
        case ZipReject::zip64_unsupported: return "zip64_unsupported";
        case ZipReject::invalid_limits: return "invalid_limits";
        case ZipReject::archive_too_large: return "archive_too_large";
        case ZipReject::central_directory_too_large:
            return "central_directory_too_large";
        case ZipReject::central_directory_truncated:
            return "central_directory_truncated";
        case ZipReject::too_many_entries: return "too_many_entries";
        case ZipReject::bad_central_signature: return "bad_central_signature";
        case ZipReject::bad_local_signature: return "bad_local_signature";
        case ZipReject::local_header_mismatch: return "local_header_mismatch";
        case ZipReject::data_beyond_archive: return "data_beyond_archive";
        case ZipReject::overlapping_data: return "overlapping_data";
        case ZipReject::duplicate_entry: return "duplicate_entry";
        case ZipReject::unsafe_path: return "unsafe_path";
        case ZipReject::encrypted_entry: return "encrypted_entry";
        case ZipReject::unsupported_flags: return "unsupported_flags";
        case ZipReject::unsupported_method: return "unsupported_method";
        case ZipReject::bomb_per_file: return "bomb_per_file";
        case ZipReject::bomb_total: return "bomb_total";
        case ZipReject::size_mismatch: return "size_mismatch";
        case ZipReject::crc_mismatch: return "crc_mismatch";
        case ZipReject::decompress_unavailable: return "decompress_unavailable";
        case ZipReject::decompress_failed: return "decompress_failed";
        case ZipReject::payload_not_found: return "payload_not_found";
        case ZipReject::payload_ambiguous: return "payload_ambiguous";
        case ZipReject::payload_invalid_name: return "payload_invalid_name";
    }
    return "unknown";
}

// Caller-set bomb bounds. Defaults are finite so a forgotten limits
// argument still fails closed against absurd archives; update flows
// should pass limits derived from the manifest/package size. The
// default archive cap mirrors update_parity.h kMaxPackageSizeBytes
// (4 GiB) without depending on that header.
struct ZipLimits {
    std::uint64_t max_per_file_uncompressed = std::uint64_t{512} << 20;
    std::uint64_t max_total_uncompressed = std::uint64_t{2} << 30;
    std::uint64_t max_entries = 10000;
    std::uint64_t max_archive_bytes = std::uint64_t{4} << 30;
    std::uint64_t max_central_directory_bytes = std::uint64_t{64} << 20;
};

inline bool limits_valid(const ZipLimits& l) {
    // Zero per-file/total means "unlimited" to a careless caller;
    // refuse it instead of silently disabling the bomb check.
    return l.max_per_file_uncompressed > 0 && l.max_total_uncompressed > 0 &&
           l.max_total_uncompressed >= l.max_per_file_uncompressed &&
           l.max_entries > 0 && l.max_archive_bytes > 0 &&
           l.max_central_directory_bytes > 0;
}

// ---------------------------------------------------------------------------
// CRC32 (IEEE, reflected; incremental form for streaming stored entries)
// ---------------------------------------------------------------------------

inline std::uint32_t crc32_update(std::uint32_t crc, const unsigned char* data,
                                  size_t len) {
    static std::uint32_t table[256];
    static bool ready = false;
    if (!ready) {
        for (std::uint32_t i = 0; i < 256; ++i) {
            std::uint32_t c = i;
            for (int k = 0; k < 8; ++k)
                c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            table[i] = c;
        }
        ready = true;
    }
    crc = ~crc;
    for (size_t i = 0; i < len; ++i)
        crc = table[(crc ^ data[i]) & 0xFFu] ^ (crc >> 8);
    return ~crc;
}
inline std::uint32_t crc32_of(const unsigned char* data, size_t len) {
    return crc32_update(0, data, len);
}

// ---------------------------------------------------------------------------
// Small string helpers (local names; no dependency on sibling headers)
// ---------------------------------------------------------------------------

inline std::string lower_ascii_of(std::string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return s;
}
inline std::string trim_of(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}
inline bool has_control_chars_of(const std::string& s) {
    for (unsigned char c : s)
        if (c < 32 || c == 127) return true;
    return false;
}
inline std::wstring utf8_to_wide_lenient(const std::string& value) {
    if (value.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, value.data(), int(value.size()),
                                nullptr, 0);
    if (n <= 0) {
        n = MultiByteToWideChar(CP_ACP, 0, value.data(), int(value.size()),
                                nullptr, 0);
        if (n <= 0) return {};
        std::wstring out(size_t(n), L'\0');
        MultiByteToWideChar(CP_ACP, 0, value.data(), int(value.size()),
                            out.data(), n);
        return out;
    }
    std::wstring out(size_t(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.data(), int(value.size()),
                        out.data(), n);
    return out;
}
inline std::string wide_to_utf8_of(const std::wstring& value) {
    if (value.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                                nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string out(size_t(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                        out.data(), n, nullptr, nullptr);
    return out;
}

// ---------------------------------------------------------------------------
// Entry-name safety
// ---------------------------------------------------------------------------
// ZIP names use '/' separators. Anything that could escape the
// destination directory on Windows (or confuse a later join) is
// rejected, including backslash tricks -- stricter than
// tools/mydm_updater.py safe_extract(), which normalizes '\' to '/'
// (its line 137) instead of rejecting it.

inline bool is_dir_entry_name(const std::string& name) {
    return !name.empty() && name.back() == '/';
}

inline std::string entry_basename_of(const std::string& name) {
    size_t slash = name.find_last_of('/');
    return slash == std::string::npos ? name : name.substr(slash + 1);
}

inline bool valid_entry_name(const std::string& name) {
    if (name.empty() || name.size() > 1024) return false;
    if (has_control_chars_of(name)) return false;
    if (name.find('\\') != std::string::npos) return false; // backslash trick
    if (name.find(':') != std::string::npos) return false;  // drive / ADS
    if (name.front() == '/') return false;                  // absolute / UNC
    if (name == "." || name == "..") return false;
    std::string body = name;
    bool dir = is_dir_entry_name(name);
    if (dir) body.pop_back(); // trailing separator of a dir entry
    if (body.empty()) return false;
    size_t pos = 0;
    while (pos <= body.size()) {
        size_t slash = body.find('/', pos);
        std::string seg = body.substr(
            pos, slash == std::string::npos ? std::string::npos : slash - pos);
        if (seg.empty()) return false;               // "//" or leading '/'
        if (seg == "." || seg == "..") return false; // traversal / dot seg
        if (seg.back() == '.' || seg.back() == ' ') return false;
        // Reserved DOS device names (with or without an extension).
        std::string stem = lower_ascii_of(seg.substr(0, seg.find('.')));
        static const char* kReserved[] = {
            "con", "prn", "aux", "nul",
            "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8",
            "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7",
            "lpt8", "lpt9",
        };
        for (const char* r : kReserved)
            if (stem == r) return false;
        if (slash == std::string::npos) break;
        pos = slash + 1;
        if (pos > body.size()) return false;
    }
    return true;
}

// A valid bare "<name>.exe" basename (no separators/drives/dots-trailing).
inline bool valid_exe_basename(const std::string& raw) {
    std::string s = trim_of(raw);
    if (s.empty() || s.size() > 255) return false;
    for (unsigned char c : s)
        if (c <= 32 || c == 127) return false; // no spaces/controls (cf. update_parity valid_package_name)
    if (s == "." || s == ".." || s.back() == '.' || s.back() == ' ')
        return false;
    if (s.find('/') != std::string::npos ||
        s.find('\\') != std::string::npos ||
        s.find(':') != std::string::npos)
        return false;
    std::string low = lower_ascii_of(s);
    if (low.size() <= 4 || low.rfind(".exe") != low.size() - 4) return false;
    return low.substr(0, low.size() - 4).find("..") == std::string::npos;
}

// ---------------------------------------------------------------------------
// Listing
// ---------------------------------------------------------------------------

struct ZipEntry {
    std::string name; // raw entry name, '/' separators, as stored
    bool is_dir = false;
    std::uint16_t method = 0; // 0 stored, 8 deflate, else reported only
    std::uint16_t flags = 0;
    std::uint32_t crc32 = 0;
    std::uint64_t compressed_size = 0;
    std::uint64_t uncompressed_size = 0;
    std::uint32_t external_attrs = 0;
    std::uint64_t local_header_offset = 0;
    std::uint64_t data_offset = 0; // first compressed byte
};

struct ZipListing {
    bool ok = false;
    ZipReject reason = ZipReject::eocd_not_found;
    std::string entry; // offending entry name when relevant
    std::vector<ZipEntry> entries;
    std::uint64_t archive_size = 0;
    std::uint64_t total_uncompressed = 0;
};

namespace detail {

inline std::uint16_t u16le(const unsigned char* p) {
    return std::uint16_t(p[0]) | (std::uint16_t(p[1]) << 8);
}
inline std::uint32_t u32le(const unsigned char* p) {
    return std::uint32_t(p[0]) | (std::uint32_t(p[1]) << 8) |
           (std::uint32_t(p[2]) << 16) | (std::uint32_t(p[3]) << 24);
}

struct FileReader {
    HANDLE handle = INVALID_HANDLE_VALUE;
    std::uint64_t size = 0;
    ~FileReader() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
    FileReader() = default;
    FileReader(const FileReader&) = delete;
    FileReader& operator=(const FileReader&) = delete;
    bool open(const std::wstring& path) {
        handle = CreateFileW(path.c_str(), GENERIC_READ,
                             FILE_SHARE_READ | FILE_SHARE_WRITE |
                                 FILE_SHARE_DELETE,
                             nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
                             nullptr);
        if (handle == INVALID_HANDLE_VALUE) return false;
        LARGE_INTEGER big{};
        if (!GetFileSizeEx(handle, &big) || big.QuadPart < 0) return false;
        size = std::uint64_t(big.QuadPart);
        return true;
    }
    bool read_at(std::uint64_t offset, void* buf, size_t len) const {
        if (offset > size || len > size - offset) return false;
        LARGE_INTEGER pos{};
        pos.QuadPart = LONGLONG(offset);
        if (!SetFilePointerEx(handle, pos, nullptr, FILE_BEGIN)) return false;
        unsigned char* out = static_cast<unsigned char*>(buf);
        size_t done = 0;
        while (done < len) {
            DWORD want = DWORD(std::min<size_t>(len - done, 1u << 20));
            DWORD got = 0;
            if (!ReadFile(handle, out + done, want, &got, nullptr) || !got)
                return false;
            done += got;
        }
        return true;
    }
};

inline bool extra_has_zip64(const unsigned char* extra, size_t len) {
    size_t pos = 0;
    while (pos + 4 <= len) {
        std::uint16_t id = u16le(extra + pos);
        std::uint16_t sz = u16le(extra + pos + 2);
        pos += 4;
        if (pos + sz > len) return false; // malformed extra: caller also checks bounds
        if (id == 0x0001) return true;
        pos += sz;
    }
    return false;
}

inline bool extra_well_formed(const unsigned char* extra, size_t len) {
    size_t pos = 0;
    while (pos + 4 <= len) {
        std::uint16_t sz = u16le(extra + pos + 2);
        pos += 4;
        if (pos + sz > len) return false;
        pos += sz;
    }
    return pos == len;
}

} // namespace detail

// Lists and fully validates the archive structure (see header comment
// for the check order). No entry data is decompressed here.
inline ZipListing list_zip(const std::wstring& zip_path,
                           const ZipLimits& limits = ZipLimits{}) {
    ZipListing out;
    auto reject = [&](ZipReject r, const std::string& entry = "") {
        out.ok = false;
        out.reason = r;
        out.entry = entry;
        out.entries.clear();
        return out;
    };
    if (!limits_valid(limits)) return reject(ZipReject::invalid_limits);
    detail::FileReader reader;
    if (!reader.open(zip_path)) return reject(ZipReject::io_error);
    out.archive_size = reader.size;
    const std::uint64_t size = reader.size;
    if (size > limits.max_archive_bytes)
        return reject(ZipReject::archive_too_large);
    if (size < 22) return reject(ZipReject::truncated_archive);

    // --- ZIP64 end-locator probe: a locator signature pinning the
    // EOCD means the real counts/offsets live in a ZIP64 record we
    // deliberately do not support. (Checked after EOCD is found,
    // against the 20 bytes immediately preceding it.)
    // --- Locate EOCD: scan the tail window backwards; the comment
    // length must land exactly on end-of-file.
    std::uint64_t window = std::min<std::uint64_t>(size, 22 + 65535);
    std::uint64_t window_start = size - window;
    std::vector<unsigned char> tail;
    tail.resize(static_cast<size_t>(window));
    if (!reader.read_at(window_start, tail.data(), tail.size()))
        return reject(ZipReject::io_error);
    std::int64_t eocd_pos = -1; // offset within tail
    for (std::int64_t i = std::int64_t(tail.size()) - 22; i >= 0; --i) {
        if (detail::u32le(tail.data() + i) != 0x06054b50u) continue;
        std::uint16_t comment = detail::u16le(tail.data() + i + 20);
        if (std::uint64_t(i) + 22 + comment == tail.size()) {
            eocd_pos = i;
            break;
        }
    }
    if (eocd_pos < 0) return reject(ZipReject::eocd_not_found);
    const unsigned char* eocd = tail.data() + eocd_pos;
    std::uint64_t eocd_offset = window_start + std::uint64_t(eocd_pos);
    std::uint16_t disk_num = detail::u16le(eocd + 4);
    std::uint16_t cd_disk = detail::u16le(eocd + 6);
    std::uint16_t entries_this_disk = detail::u16le(eocd + 8);
    std::uint16_t entries_total = detail::u16le(eocd + 10);
    std::uint32_t cd_size32 = detail::u32le(eocd + 12);
    std::uint32_t cd_offset32 = detail::u32le(eocd + 16);
    if (entries_this_disk == 0xFFFF || entries_total == 0xFFFF ||
        cd_size32 == 0xFFFFFFFFu || cd_offset32 == 0xFFFFFFFFu)
        return reject(ZipReject::zip64_unsupported);
    if (eocd_offset >= 20) {
        unsigned char locator[20];
        if (reader.read_at(eocd_offset - 20, locator, sizeof(locator)) &&
            detail::u32le(locator) == 0x07064b50u)
            return reject(ZipReject::zip64_unsupported);
    }
    if (disk_num != 0 || cd_disk != 0 || entries_this_disk != entries_total)
        return reject(ZipReject::multi_disk);
    if (entries_total > limits.max_entries)
        return reject(ZipReject::too_many_entries);
    std::uint64_t cd_size = cd_size32;
    std::uint64_t cd_offset = cd_offset32;
    if (cd_size > limits.max_central_directory_bytes)
        return reject(ZipReject::central_directory_too_large);
    if (cd_offset > eocd_offset || cd_size > eocd_offset - cd_offset)
        return reject(ZipReject::central_directory_truncated);
    if (cd_size == 0 && entries_total != 0)
        return reject(ZipReject::central_directory_truncated);

    std::vector<unsigned char> cd;
    cd.resize(static_cast<size_t>(cd_size));
    if (cd_size > 0 && !reader.read_at(cd_offset, cd.data(), cd.size()))
        return reject(ZipReject::io_error);

    std::vector<ZipEntry> entries;
    entries.reserve(entries_total);
    size_t pos = 0;
    std::uint64_t total_uncompressed = 0;
    for (std::uint32_t idx = 0; idx < entries_total; ++idx) {
        if (pos + 46 > cd.size())
            return reject(ZipReject::central_directory_truncated);
        const unsigned char* rec = cd.data() + pos;
        if (detail::u32le(rec) != 0x02014b50u)
            return reject(ZipReject::bad_central_signature);
        ZipEntry e;
        e.flags = detail::u16le(rec + 8);
        e.method = detail::u16le(rec + 10);
        e.crc32 = detail::u32le(rec + 16);
        std::uint32_t comp32 = detail::u32le(rec + 20);
        std::uint32_t uncomp32 = detail::u32le(rec + 24);
        std::uint16_t name_len = detail::u16le(rec + 28);
        std::uint16_t extra_len = detail::u16le(rec + 30);
        std::uint16_t comment_len = detail::u16le(rec + 32);
        std::uint16_t disk_start = detail::u16le(rec + 34);
        e.external_attrs = detail::u32le(rec + 38);
        std::uint32_t local_off32 = detail::u32le(rec + 42);
        size_t rec_total = 46 + size_t(name_len) + extra_len + comment_len;
        if (pos + rec_total > cd.size())
            return reject(ZipReject::central_directory_truncated);
        const unsigned char* name_ptr = rec + 46;
        e.name.assign(reinterpret_cast<const char*>(name_ptr), name_len);
        const unsigned char* extra_ptr = name_ptr + name_len;
        if (!detail::extra_well_formed(extra_ptr, extra_len))
            return reject(ZipReject::central_directory_truncated, e.name);
        // ZIP64: saturated fields or a ZIP64 extra field. Explicit,
        // never widened.
        if (comp32 == 0xFFFFFFFFu || uncomp32 == 0xFFFFFFFFu ||
            local_off32 == 0xFFFFFFFFu || disk_start == 0xFFFF ||
            detail::extra_has_zip64(extra_ptr, extra_len))
            return reject(ZipReject::zip64_unsupported, e.name);
        if (disk_start != 0) return reject(ZipReject::multi_disk, e.name);
        // Encryption: flag bit 0 (traditional) or bit 6 (strong).
        if (e.flags & 0x0001u || e.flags & 0x0040u)
            return reject(ZipReject::encrypted_entry, e.name);
        // Bits 1-2 (compression options), 3 (data descriptor) and 11
        // (UTF-8 name) are the only other tolerated bits.
        if (e.flags & ~std::uint16_t(0x080Eu))
            return reject(ZipReject::unsupported_flags, e.name);
        e.compressed_size = comp32;
        e.uncompressed_size = uncomp32;
        e.local_header_offset = local_off32;
        e.is_dir = is_dir_entry_name(e.name);
        if (!valid_entry_name(e.name))
            return reject(ZipReject::unsafe_path, e.name);
        // Symlink / non-regular Unix types in the high external attrs.
        std::uint32_t unix_mode = e.external_attrs >> 16;
        if (unix_mode != 0) {
            std::uint32_t type = unix_mode & 0xF000u;
            if (type == 0xA000u) // symlink
                return reject(ZipReject::unsafe_path, e.name);
            if (type != 0 && type != 0x8000u && type != 0x4000u)
                return reject(ZipReject::unsafe_path, e.name);
        }
        if (e.is_dir && (e.compressed_size != 0 || e.uncompressed_size != 0))
            return reject(ZipReject::size_mismatch, e.name);
        if (e.uncompressed_size > limits.max_per_file_uncompressed)
            return reject(ZipReject::bomb_per_file, e.name);
        if (total_uncompressed > limits.max_total_uncompressed ||
            e.uncompressed_size >
                limits.max_total_uncompressed - total_uncompressed)
            return reject(ZipReject::bomb_total, e.name);
        total_uncompressed += e.uncompressed_size;
        if (e.method == 0 && e.compressed_size != e.uncompressed_size)
            return reject(ZipReject::size_mismatch, e.name);
        entries.push_back(std::move(e));
        pos += rec_total;
    }
    if (pos != cd.size())
        return reject(ZipReject::central_directory_truncated);

    // Duplicates (case-insensitive full name) and file-vs-child
    // conflicts ("a" stored as a file while "a/b" also exists).
    {
        std::unordered_set<std::string> seen;
        seen.reserve(entries.size() * 2);
        for (const ZipEntry& e : entries) {
            if (!seen.insert(lower_ascii_of(e.name)).second)
                return reject(ZipReject::duplicate_entry, e.name);
        }
        std::unordered_set<std::string> files;
        for (const ZipEntry& e : entries)
            if (!e.is_dir) files.insert(lower_ascii_of(e.name));
        for (const ZipEntry& e : entries) {
            std::string low = lower_ascii_of(e.name);
            size_t slash = low.find('/');
            while (slash != std::string::npos) {
                if (files.count(low.substr(0, slash)))
                    return reject(ZipReject::duplicate_entry, e.name);
                slash = low.find('/', slash + 1);
            }
        }
    }

    // Local-header validation and byte-range overlap checks.
    struct Range { std::uint64_t begin, end; const ZipEntry* entry; };
    std::vector<Range> ranges;
    ranges.reserve(entries.size());
    for (ZipEntry& e : entries) {
        unsigned char local[30];
        if (e.local_header_offset > size ||
            size - e.local_header_offset < 30)
            return reject(ZipReject::truncated_archive, e.name);
        if (!reader.read_at(e.local_header_offset, local, sizeof(local)))
            return reject(ZipReject::io_error, e.name);
        if (detail::u32le(local) != 0x04034b50u)
            return reject(ZipReject::bad_local_signature, e.name);
        std::uint16_t l_flags = detail::u16le(local + 6);
        std::uint16_t l_method = detail::u16le(local + 8);
        std::uint32_t l_crc = detail::u32le(local + 14);
        std::uint32_t l_comp = detail::u32le(local + 18);
        std::uint32_t l_uncomp = detail::u32le(local + 22);
        std::uint16_t l_name_len = detail::u16le(local + 26);
        std::uint16_t l_extra_len = detail::u16le(local + 28);
        if (l_method != e.method || l_flags != e.flags)
            return reject(ZipReject::local_header_mismatch, e.name);
        if (l_comp == 0xFFFFFFFFu || l_uncomp == 0xFFFFFFFFu)
            return reject(ZipReject::zip64_unsupported, e.name);
        bool descriptor = (e.flags & 0x0008u) != 0;
        if (!descriptor &&
            (l_crc != e.crc32 || l_comp != e.compressed_size ||
             l_uncomp != e.uncompressed_size))
            return reject(ZipReject::local_header_mismatch, e.name);
        if (descriptor) {
            // Local sizes may be zero (filled by the descriptor after
            // the data) or already-correct; anything else conflicts.
            if ((l_comp != 0 && l_comp != e.compressed_size) ||
                (l_uncomp != 0 && l_uncomp != e.uncompressed_size) ||
                (l_crc != 0 && l_crc != e.crc32))
                return reject(ZipReject::local_header_mismatch, e.name);
        }
        std::uint64_t header_end = e.local_header_offset + 30;
        if (header_end > size || l_name_len > size - header_end)
            return reject(ZipReject::truncated_archive, e.name);
        if (std::uint64_t(l_name_len) != e.name.size())
            return reject(ZipReject::local_header_mismatch, e.name);
        std::vector<unsigned char> l_name(l_name_len);
        if (l_name_len > 0 &&
            !reader.read_at(header_end, l_name.data(), l_name.size()))
            return reject(ZipReject::io_error, e.name);
        if (std::memcmp(l_name.data(), e.name.data(), e.name.size()) != 0)
            return reject(ZipReject::local_header_mismatch, e.name);
        std::uint64_t data_off = header_end + l_name_len + l_extra_len;
        if (data_off > size) return reject(ZipReject::truncated_archive, e.name);
        // (A ZIP64 extra in the LOCAL header is rejected too.)
        if (l_extra_len > 0) {
            std::vector<unsigned char> l_extra(l_extra_len);
            if (!reader.read_at(header_end + l_name_len, l_extra.data(),
                                l_extra.size()))
                return reject(ZipReject::io_error, e.name);
            if (!detail::extra_well_formed(l_extra.data(), l_extra.size()))
                return reject(ZipReject::local_header_mismatch, e.name);
            if (detail::extra_has_zip64(l_extra.data(), l_extra.size()))
                return reject(ZipReject::zip64_unsupported, e.name);
        }
        if (e.compressed_size > size - data_off)
            return reject(ZipReject::data_beyond_archive, e.name);
        e.data_offset = data_off;
        std::uint64_t data_end = data_off + e.compressed_size;
        if (e.local_header_offset >= cd_offset || data_end > cd_offset) {
            // Entry bytes running into the central directory: only
            // meaningful when a CD exists (entries_total > 0 here).
            if (entries_total > 0)
                return reject(ZipReject::overlapping_data, e.name);
        }
        ranges.push_back({e.local_header_offset, data_end, &e});
    }
    std::sort(ranges.begin(), ranges.end(),
              [](const Range& a, const Range& b) { return a.begin < b.begin; });
    for (size_t i = 1; i < ranges.size(); ++i) {
        if (ranges[i].begin < ranges[i - 1].end)
            return reject(ZipReject::overlapping_data, ranges[i].entry->name);
    }

    out.entries = std::move(entries);
    out.total_uncompressed = total_uncompressed;
    out.ok = true;
    out.reason = ZipReject::none;
    return out;
}

// ---------------------------------------------------------------------------
// Payload selection
// ---------------------------------------------------------------------------

struct PayloadSelection {
    bool ok = false;
    ZipReject reason = ZipReject::payload_not_found;
    size_t index = 0; // valid only when ok
    ZipEntry entry;   // valid only when ok
};

// Returns the UNIQUE file entry whose basename matches the expected exe
// basename (case-insensitive), or rejects. See the header comment for
// how this relates to tools/mydm_updater.py's root/payload/ rule.
inline PayloadSelection select_payload_entry(
        const std::vector<ZipEntry>& entries,
        const std::string& expected_exe_basename) {
    PayloadSelection s;
    if (!valid_exe_basename(expected_exe_basename)) {
        s.reason = ZipReject::payload_invalid_name;
        return s;
    }
    std::string want = lower_ascii_of(trim_of(expected_exe_basename));
    size_t found = 0;
    bool have = false;
    for (size_t i = 0; i < entries.size(); ++i) {
        const ZipEntry& e = entries[i];
        if (e.is_dir) continue;
        if (lower_ascii_of(entry_basename_of(e.name)) != want) continue;
        if (have) {
            s.reason = ZipReject::payload_ambiguous;
            return s;
        }
        have = true;
        found = i;
    }
    if (!have) {
        s.reason = ZipReject::payload_not_found;
        return s;
    }
    s.ok = true;
    s.reason = ZipReject::none;
    s.index = found;
    s.entry = entries[found];
    return s;
}

// ---------------------------------------------------------------------------
// CRC-verified extraction
// ---------------------------------------------------------------------------

// Injectable raw-DEFLATE decompressor. Contract: consume exactly
// `compressed` (one method-8 entry's data), append the decompressed
// bytes to `out`, return false on any malformed stream. The caller
// (this header) re-validates output size and CRC32 afterwards, so a
// buggy/malicious callback cannot smuggle wrong bytes through.
using DecompressCallback = bool (*)(void* ctx,
                                    const std::vector<unsigned char>& compressed,
                                    std::vector<unsigned char>& out);

// ---------------------------------------------------------------------------
// Native raw-DEFLATE (RFC 1951) inflate -- the production default
// ---------------------------------------------------------------------------
// Bit-precise LSB-first reader; Huffman codes are canonical and read
// most-significant-bit first per RFC 1951 section 3.1.1. The LZ77
// window is the full 32 KiB the format allows: a match distance must
// be <= 32768 and <= bytes already produced (overlapping copies with
// distance < length are handled byte by byte). Oversubscribed Huffman
// codes are rejected; incomplete codes are tolerated only insofar as
// an unassigned bit pattern fails to decode (this covers the legal
// single-distance-code shapes zlib emits). Output is capped at
// max_output bytes of NEW output appended to `out`; on any failure
// `out` is truncated back to its entry size and false is returned.
// Trailing bytes after the final block (beyond the padding bits of
// the last consumed byte) are rejected, matching the old zlib
// callback's avail_in==0 requirement.

namespace detail {

struct InflateBitReader {
    const unsigned char* data = nullptr;
    size_t size = 0;
    size_t bitpos = 0;
    bool get_bit(int& out) {
        size_t byte = bitpos >> 3;
        if (byte >= size) return false;
        out = int((data[byte] >> (bitpos & 7u)) & 1u);
        ++bitpos;
        return true;
    }
    bool get_bits(int n, int& out) {
        out = 0;
        for (int i = 0; i < n; ++i) {
            int b = 0;
            if (!get_bit(b)) return false;
            out |= b << i;
        }
        return true;
    }
};

struct InflateHuffman {
    std::uint16_t counts[16] = {};
    std::uint16_t symbols[288] = {};
    bool empty = false; // true only for the tolerated no-dist-code shape
};

inline bool build_inflate_huffman(const unsigned char* lengths, int n,
                                  bool allow_empty, InflateHuffman& h) {
    h = InflateHuffman{};
    if (n <= 0 || n > 288) return false;
    for (int i = 0; i < n; ++i) {
        if (lengths[i] > 15) return false;
        ++h.counts[lengths[i]];
    }
    std::uint32_t total = 0;
    for (int len = 1; len <= 15; ++len) total += h.counts[len];
    if (total == 0) {
        if (!allow_empty) return false;
        h.empty = true;
        return true;
    }
    // Oversubscribed check (Kraft left-side walk). Incomplete codes
    // (left > 0 at the end) are NOT rejected here: decoding an
    // unassigned pattern fails in decode_inflate_huffman() instead.
    int left = 1;
    for (int len = 1; len <= 15; ++len) {
        left <<= 1;
        left -= int(h.counts[len]);
        if (left < 0) return false;
    }
    std::uint16_t offs[16] = {};
    for (int len = 1; len < 15; ++len)
        offs[len + 1] = std::uint16_t(offs[len] + h.counts[len]);
    for (int i = 0; i < n; ++i)
        if (lengths[i] != 0) h.symbols[offs[lengths[i]]++] = std::uint16_t(i);
    return true;
}

inline int decode_inflate_huffman(InflateBitReader& br,
                                  const InflateHuffman& h) {
    if (h.empty) return -1;
    int code = 0;
    int first = 0;
    int index = 0;
    for (int len = 1; len <= 15; ++len) {
        int b = 0;
        if (!br.get_bit(b)) return -1;
        code |= b;
        int count = h.counts[len];
        if (code - first < count)
            return h.symbols[index + (code - first)];
        index += count;
        first = (first + count) << 1;
        code <<= 1;
    }
    return -1;
}

} // namespace detail

// Default cap for the bare DecompressCallback path (matches the
// default ZipLimits per-file cap). The extraction path passes the
// stricter per-entry declared size instead; see below.
inline constexpr std::uint64_t kNativeInflateMaxOutput =
    std::uint64_t{512} << 20;

// Appends the raw-DEFLATE decoding of data[0..len) to `out`, failing
// (and truncating `out` back to its entry size) on any corrupt input
// or if the new output would exceed max_output bytes.
inline bool inflate_raw(const unsigned char* data, size_t len,
                        std::vector<unsigned char>& out,
                        std::uint64_t max_output) {
    static const int kLenBase[29] = {
        3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27,
        31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
    static const int kLenExtra[29] = {
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
        3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
    static const int kDistBase[30] = {
        1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97,
        129, 193, 257, 385, 513, 769, 1025, 1537,
        2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577};
    static const int kDistExtra[30] = {
        0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
        7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};
    const size_t entry_size = out.size();
    auto fail = [&]() {
        out.resize(entry_size);
        return false;
    };
    if (len == 0 || data == nullptr) return fail();
    if (std::uint64_t(entry_size) > max_output) return fail();
    auto would_exceed = [&](std::uint64_t add) {
        std::uint64_t cur = std::uint64_t(out.size() - entry_size);
        return add > max_output || cur > max_output - add;
    };
    detail::InflateBitReader br{data, len, 0};
    bool final_block = false;
    while (!final_block) {
        int bfinal = 0, btype = 0;
        if (!br.get_bits(1, bfinal) || !br.get_bits(2, btype)) return fail();
        final_block = bfinal != 0;
        if (btype == 0) {
            // Stored: skip to the next byte boundary, then LEN/NLEN.
            br.bitpos = (br.bitpos + 7u) / 8u * 8u;
            size_t bytepos = br.bitpos >> 3;
            if (bytepos > len || len - bytepos < 4) return fail();
            unsigned int slen = unsigned(data[bytepos]) |
                                (unsigned(data[bytepos + 1]) << 8);
            unsigned int snlen = unsigned(data[bytepos + 2]) |
                                 (unsigned(data[bytepos + 3]) << 8);
            if ((slen ^ snlen) != 0xFFFFu) return fail();
            bytepos += 4;
            if (slen > len - bytepos) return fail();
            if (would_exceed(slen)) return fail();
            out.insert(out.end(), data + bytepos, data + bytepos + slen);
            br.bitpos = (bytepos + slen) << 3;
            continue;
        }
        detail::InflateHuffman lit, dist;
        if (btype == 1) {
            unsigned char litlen[288];
            unsigned char distlen[32];
            for (int i = 0; i < 288; ++i)
                litlen[i] = static_cast<unsigned char>(i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8);
            for (int i = 0; i < 32; ++i) distlen[i] = 5;
            if (!detail::build_inflate_huffman(litlen, 288, false, lit) ||
                !detail::build_inflate_huffman(distlen, 32, false, dist))
                return fail();
        } else if (btype == 2) {
            int hlit = 0, hdist = 0, hclen = 0;
            if (!br.get_bits(5, hlit) || !br.get_bits(5, hdist) ||
                !br.get_bits(4, hclen))
                return fail();
            hlit += 257;
            hdist += 1;
            hclen += 4;
            if (hlit > 288 || hdist > 32) return fail();
            static const int kOrder[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5,
                                           11, 4, 12, 3, 13, 2, 14, 1, 15};
            unsigned char clen[19] = {};
            for (int i = 0; i < hclen; ++i) {
                int v = 0;
                if (!br.get_bits(3, v)) return fail();
                clen[kOrder[i]] = static_cast<unsigned char>(v);
            }
            detail::InflateHuffman ch;
            if (!detail::build_inflate_huffman(clen, 19, false, ch))
                return fail();
            unsigned char lens[320] = {};
            int total = hlit + hdist;
            for (int i = 0; i < total;) {
                int sym = detail::decode_inflate_huffman(br, ch);
                if (sym < 0) return fail();
                if (sym < 16) {
                    lens[i++] = static_cast<unsigned char>(sym);
                    continue;
                }
                int rep = 0;
                unsigned char prev = 0;
                int v = 0;
                if (sym == 16) {
                    if (i == 0 || !br.get_bits(2, v)) return fail();
                    rep = 3 + v;
                    prev = lens[i - 1];
                } else if (sym == 17) {
                    if (!br.get_bits(3, v)) return fail();
                    rep = 3 + v;
                } else if (sym == 18) {
                    if (!br.get_bits(7, v)) return fail();
                    rep = 11 + v;
                } else {
                    return fail();
                }
                if (rep > total - i) return fail();
                while (rep-- > 0) lens[i++] = prev;
            }
            if (lens[256] == 0) return fail(); // no end-of-block code
            if (!detail::build_inflate_huffman(lens, hlit, false, lit) ||
                !detail::build_inflate_huffman(lens + hlit, hdist, true,
                                               dist))
                return fail();
        } else {
            return fail(); // btype == 3: reserved
        }
        for (;;) {
            int sym = detail::decode_inflate_huffman(br, lit);
            if (sym < 0) return fail();
            if (sym < 256) {
                if (would_exceed(1)) return fail();
                out.push_back(static_cast<unsigned char>(sym));
                continue;
            }
            if (sym == 256) break;
            if (sym > 285) return fail(); // 286/287 are invalid codes
            int idx = sym - 257;
            int extra = 0;
            if (kLenExtra[idx] > 0 && !br.get_bits(kLenExtra[idx], extra))
                return fail();
            std::uint32_t length =
                std::uint32_t(kLenBase[idx] + extra);
            int dsym = detail::decode_inflate_huffman(br, dist);
            if (dsym < 0 || dsym >= 30) return fail();
            int dextra = 0;
            if (kDistExtra[dsym] > 0 &&
                !br.get_bits(kDistExtra[dsym], dextra))
                return fail();
            std::uint32_t distv =
                std::uint32_t(kDistBase[dsym] + dextra);
            if (distv == 0 || distv > 32768u ||
                distv > out.size() - entry_size)
                return fail(); // beyond this stream's produced window
            if (would_exceed(length)) return fail();
            for (std::uint32_t i = 0; i < length; ++i)
                out.push_back(out[out.size() - distv]);
        }
    }
    // The stream must end with the final block: only the padding bits
    // of the last consumed byte may remain unread.
    if (((br.bitpos + 7u) >> 3) != len) return fail();
    return true;
}

// Production DecompressCallback: native inflate capped at the
// vendored per-file default. extract_entry_to_file() intercepts this
// exact callback and re-caps at the entry's declared size.
inline bool native_inflate_callback(void* /*ctx*/,
                                    const std::vector<unsigned char>& compressed,
                                    std::vector<unsigned char>& out) {
    return inflate_raw(compressed.data(), compressed.size(), out,
                       kNativeInflateMaxOutput);
}

#ifdef MYDM_ZIP_HAVE_ZLIB
// Optional alternative seam over libz (NOT the default, NOT
// required): raw-inflate callback. Requires <zlib.h> and -lz.
inline bool zlib_inflate_callback(void* /*ctx*/,
                                  const std::vector<unsigned char>& compressed,
                                  std::vector<unsigned char>& out) {
    if (compressed.size() > 0x7FFFFFFFu) return false;
    z_stream strm{};
    strm.next_in = const_cast<Bytef*>(compressed.data());
    strm.avail_in = uInt(compressed.size());
    if (inflateInit2(&strm, -MAX_WBITS) != Z_OK) return false;
    unsigned char chunk[64 * 1024];
    int rc = Z_OK;
    while (rc == Z_OK) {
        strm.next_out = chunk;
        strm.avail_out = sizeof(chunk);
        rc = inflate(&strm, Z_FINISH);
        size_t produced = sizeof(chunk) - strm.avail_out;
        out.insert(out.end(), chunk, chunk + produced);
        if (rc == Z_STREAM_END) break;
        if (rc != Z_OK && rc != Z_BUF_ERROR) break;
        if (rc == Z_BUF_ERROR && produced == 0) { rc = Z_DATA_ERROR; break; }
    }
    inflateEnd(&strm);
    return rc == Z_STREAM_END && strm.avail_in == 0;
}
#endif

// The production default: the in-header native inflate decoder.
// No -lz or MYDM_ZIP_HAVE_ZLIB needed.
inline DecompressCallback default_decompress_callback() {
    return &native_inflate_callback;
}

struct ExtractOptions {
    ZipLimits limits;
    DecompressCallback decompress = nullptr; // deflate only; stored needs none
    void* decompress_ctx = nullptr;
    bool use_default_decompress = true; // when decompress==nullptr
};

struct ExtractResult {
    bool ok = false;
    ZipReject reason = ZipReject::io_error;
    std::string entry; // entry being processed on failure
    size_t files_written = 0;
    size_t dirs_created = 0;
    std::uint64_t bytes_written = 0; // total uncompressed bytes written
};

namespace detail {

inline std::wstring parent_dir_w(const std::wstring& path) {
    size_t slash = path.find_last_of(L"/\\");
    if (slash == std::wstring::npos) return L"";
    return path.substr(0, slash);
}
inline bool ensure_directory_w(const std::wstring& dir_in) {
    if (dir_in.empty()) return false;
    std::wstring dir = dir_in;
    while (dir.size() > 3 && (dir.back() == L'/' || dir.back() == L'\\'))
        dir.pop_back();
    DWORD attrs = GetFileAttributesW(dir.c_str());
    if (attrs != INVALID_FILE_ATTRIBUTES &&
        (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0)
        return true;
    std::wstring parent = parent_dir_w(dir);
    if (!parent.empty() && parent != dir && !ensure_directory_w(parent))
        return false;
    if (CreateDirectoryW(dir.c_str(), nullptr)) return true;
    attrs = GetFileAttributesW(dir.c_str());
    return GetLastError() == ERROR_ALREADY_EXISTS &&
           attrs != INVALID_FILE_ATTRIBUTES &&
           (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0;
}
inline bool ensure_parent_w(const std::wstring& path) {
    std::wstring parent = parent_dir_w(path);
    return parent.empty() || ensure_directory_w(parent);
}
inline std::wstring full_path_w(const std::wstring& path) {
    std::vector<wchar_t> buf(32768);
    DWORD n = GetFullPathNameW(path.c_str(), DWORD(buf.size()), buf.data(),
                               nullptr);
    if (n == 0 || n >= buf.size()) return path;
    return std::wstring(buf.data(), n);
}
inline std::wstring lower_w(std::wstring s) {
    for (wchar_t& c : s)
        if (c >= L'A' && c <= L'Z') c = wchar_t(c - L'A' + L'a');
    return s;
}
// True when `path` (both already GetFullPathName-normalized) is the
// root itself or strictly underneath it, case-insensitively.
inline bool path_under_root_w(const std::wstring& root_full,
                              const std::wstring& path_full) {
    std::wstring root = lower_w(root_full);
    std::wstring path = lower_w(path_full);
    if (path == root) return true;
    if (root.empty()) return false;
    if (root.back() == L'/') root.back() = L'\\';
    if (root.back() != L'\\') root.push_back(L'\\');
    return path.size() > root.size() && path.compare(0, root.size(), root) == 0;
}
inline std::wstring join_under_w(const std::wstring& root,
                                 const std::string& entry_name) {
    std::wstring rel = utf8_to_wide_lenient(entry_name);
    std::wstring out = root;
    while (!out.empty() && (out.back() == L'/' || out.back() == L'\\'))
        out.pop_back();
    if (!out.empty() && !rel.empty()) out.push_back(L'\\');
    for (wchar_t c : rel) {
        if (c == L'/') c = L'\\';
        out.push_back(c);
    }
    return out;
}

} // namespace detail

inline DecompressCallback effective_decompress(const ExtractOptions& opt) {
    if (opt.decompress) return opt.decompress;
    if (opt.use_default_decompress) return default_decompress_callback();
    return nullptr;
}

// Extracts one already-listed entry to dest_file (parent created).
// On failure the partial destination is deleted.
inline ExtractResult extract_entry_to_file(const detail::FileReader& reader,
                                           const ZipEntry& entry,
                                           const std::wstring& dest_file,
                                           const ExtractOptions& opt) {
    ExtractResult r;
    auto fail = [&](ZipReject reason) {
        r.ok = false;
        r.reason = reason;
        r.entry = entry.name;
        DeleteFileW(dest_file.c_str());
        return r;
    };
    if (entry.is_dir) return fail(ZipReject::size_mismatch);
    if (!detail::ensure_parent_w(dest_file)) return fail(ZipReject::io_error);
    HANDLE out = CreateFileW(dest_file.c_str(), GENERIC_WRITE, 0, nullptr,
                             CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (out == INVALID_HANDLE_VALUE) return fail(ZipReject::io_error);
    bool good = true;
    ZipReject reason = ZipReject::none;
    std::uint64_t written = 0;
    if (entry.method == 0) {
        std::uint32_t crc = 0;
        std::vector<unsigned char> buf(64 * 1024);
        std::uint64_t remaining = entry.compressed_size;
        std::uint64_t offset = entry.data_offset;
        while (remaining > 0 && good) {
            size_t want = size_t(std::min<std::uint64_t>(remaining, buf.size()));
            if (!reader.read_at(offset, buf.data(), want)) {
                good = false; reason = ZipReject::io_error; break;
            }
            DWORD put = 0;
            if (!WriteFile(out, buf.data(), DWORD(want), &put, nullptr) ||
                put != want) {
                good = false; reason = ZipReject::io_error; break;
            }
            crc = crc32_update(crc, buf.data(), want);
            written += want;
            remaining -= want;
            offset += want;
        }
        if (good && written != entry.uncompressed_size) {
            good = false; reason = ZipReject::size_mismatch;
        }
        if (good && crc != entry.crc32) {
            good = false; reason = ZipReject::crc_mismatch;
        }
    } else if (entry.method == 8) {
        DecompressCallback cb = effective_decompress(opt);
        if (!cb) {
            good = false; reason = ZipReject::decompress_unavailable;
        } else {
            std::vector<unsigned char> compressed(
                static_cast<size_t>(entry.compressed_size));
            std::vector<unsigned char> plain;
            plain.reserve(size_t(std::min<std::uint64_t>(
                entry.uncompressed_size, std::uint64_t{64} << 20)));
            if (entry.compressed_size > 0 &&
                !reader.read_at(entry.data_offset, compressed.data(),
                                compressed.size())) {
                good = false; reason = ZipReject::io_error;
            } else if (!([&]() {
                           // The native default is re-capped at this
                           // entry's declared uncompressed size so a
                           // stream expanding past it fails during
                           // inflate instead of after allocating it.
                           // Any other callback keeps the plain seam.
                           if (cb == &native_inflate_callback)
                               return inflate_raw(compressed.data(),
                                                  compressed.size(), plain,
                                                  entry.uncompressed_size);
                           return cb(opt.decompress_ctx, compressed, plain);
                       }())) {
                good = false; reason = ZipReject::decompress_failed;
            } else if (plain.size() != entry.uncompressed_size) {
                good = false; reason = ZipReject::size_mismatch;
            } else if (crc32_of(plain.data(), plain.size()) != entry.crc32) {
                good = false; reason = ZipReject::crc_mismatch;
            } else {
                size_t done = 0;
                while (done < plain.size()) {
                    DWORD want = DWORD(std::min<size_t>(
                        plain.size() - done, std::size_t{1} << 20));
                    DWORD put = 0;
                    if (!WriteFile(out, plain.data() + done, want, &put,
                                   nullptr) ||
                        put != want) {
                        good = false; reason = ZipReject::io_error; break;
                    }
                    done += want;
                }
                written = done;
            }
        }
    } else {
        good = false; reason = ZipReject::unsupported_method;
    }
    if (good && !FlushFileBuffers(out)) { good = false; reason = ZipReject::io_error; }
    CloseHandle(out);
    if (!good) return fail(reason);
    r.ok = true;
    r.reason = ZipReject::none;
    r.files_written = 1;
    r.bytes_written = written;
    return r;
}

// Extracts the whole (validated) archive under dest_dir. Directory
// entries create directories; file entries are CRC32-verified. On any
// failure every file this call created is deleted (directories are
// left in place) and the result names the offending entry -- callers
// should still discard the whole staging dir on failure.
inline ExtractResult extract_zip(const std::wstring& zip_path,
                                 const std::wstring& dest_dir,
                                 const ExtractOptions& opt) {
    ExtractResult total;
    ZipListing listing = list_zip(zip_path, opt.limits);
    if (!listing.ok) {
        total.reason = listing.reason;
        total.entry = listing.entry;
        return total;
    }
    if (!detail::ensure_directory_w(dest_dir)) {
        total.reason = ZipReject::io_error;
        return total;
    }
    std::wstring dest_root = detail::full_path_w(dest_dir);
    detail::FileReader reader;
    if (!reader.open(zip_path)) {
        total.reason = ZipReject::io_error;
        return total;
    }
    std::vector<std::wstring> created_files;
    auto fail_all = [&](const ExtractResult& one) {
        for (const std::wstring& f : created_files) DeleteFileW(f.c_str());
        ExtractResult r = total;
        r.ok = false;
        r.reason = one.reason;
        r.entry = one.entry;
        return r;
    };
    for (const ZipEntry& e : listing.entries) {
        std::wstring dest = detail::join_under_w(dest_dir, e.name);
        std::wstring dest_full = detail::full_path_w(dest);
        if (!detail::path_under_root_w(dest_root, dest_full)) {
            ExtractResult one;
            one.reason = ZipReject::unsafe_path;
            one.entry = e.name;
            return fail_all(one);
        }
        if (e.is_dir) {
            if (!detail::ensure_directory_w(dest)) {
                ExtractResult one;
                one.reason = ZipReject::io_error;
                one.entry = e.name;
                return fail_all(one);
            }
            ++total.dirs_created;
            continue;
        }
        ExtractResult one = extract_entry_to_file(reader, e, dest, opt);
        if (!one.ok) return fail_all(one);
        created_files.push_back(dest);
        ++total.files_written;
        total.bytes_written += one.bytes_written;
    }
    total.ok = true;
    total.reason = ZipReject::none;
    return total;
}

// The updater_service insertion-point helper: list + select the unique
// payload exe + extract ONLY it to dest_file (the path the service
// then renames into place). selected_out receives the chosen entry.
inline ExtractResult extract_payload_to_file(
        const std::wstring& zip_path, const std::string& expected_exe_basename,
        const std::wstring& dest_file, const ExtractOptions& opt,
        ZipEntry& selected_out) {
    ExtractResult total;
    ZipListing listing = list_zip(zip_path, opt.limits);
    if (!listing.ok) {
        total.reason = listing.reason;
        total.entry = listing.entry;
        return total;
    }
    PayloadSelection sel = select_payload_entry(listing.entries,
                                                expected_exe_basename);
    if (!sel.ok) {
        total.reason = sel.reason;
        return total;
    }
    selected_out = sel.entry;
    detail::FileReader reader;
    if (!reader.open(zip_path)) {
        total.reason = ZipReject::io_error;
        total.entry = sel.entry.name;
        return total;
    }
    return extract_entry_to_file(reader, sel.entry, dest_file, opt);
}

// ---------------------------------------------------------------------------
// Detached-mode argv + step plan (pure)
// ---------------------------------------------------------------------------
// Native detached argv (task-specified shape; see header comment for
// the mapping to app/updater.py launch()'s Python flags):
//   --pid <pid> --staged <path> --target <exe> --backup-exe <path>
//   --backup-db <path> --health-db <path>
// All six flags are required exactly once. Paths are stored as given
// (UTF-8 bytes, update_parity.h style); the Win32 executor converts
// with its wide helper when it acts.

enum class DetachedReject {
    none,
    unknown_flag,
    duplicate_flag,
    missing_value,
    missing_required,
    invalid_pid,
    invalid_path,
    path_collision,
    invalid_staged_hash,
    invalid_payload_name,
    backups_not_done,
    invalid_args,
};

inline const char* to_string(DetachedReject r) {
    switch (r) {
        case DetachedReject::none: return "none";
        case DetachedReject::unknown_flag: return "unknown_flag";
        case DetachedReject::duplicate_flag: return "duplicate_flag";
        case DetachedReject::missing_value: return "missing_value";
        case DetachedReject::missing_required: return "missing_required";
        case DetachedReject::invalid_pid: return "invalid_pid";
        case DetachedReject::invalid_path: return "invalid_path";
        case DetachedReject::path_collision: return "path_collision";
        case DetachedReject::invalid_staged_hash: return "invalid_staged_hash";
        case DetachedReject::invalid_payload_name:
            return "invalid_payload_name";
        case DetachedReject::backups_not_done: return "backups_not_done";
        case DetachedReject::invalid_args: return "invalid_args";
    }
    return "unknown";
}

struct DetachedArgs {
    bool ok = false;
    DetachedReject reason = DetachedReject::missing_required;
    std::string failed_flag; // flag token behind the rejection, if any
    std::uint32_t pid = 0;
    std::string staged_path;   // verified staged package (.zip)
    std::string target_exe;    // exe to replace
    std::string backup_exe;    // parent-made rollback exe
    std::string backup_db;     // parent-made rollback db
    std::string health_db;     // health self-test db path
};

namespace detail {

// Windows-style equality key: lowercase, '/'=='\\', "." segments
// dropped, trailing separators dropped. (".." segments are rejected
// by the caller before this matters.)
inline std::string windows_path_key(const std::string& raw) {
    std::string s = lower_ascii_of(trim_of(raw));
    for (char& c : s)
        if (c == '\\') c = '/';
    std::string out;
    size_t i = 0;
    while (i < s.size()) {
        size_t slash = s.find('/', i);
        std::string seg = s.substr(
            i, slash == std::string::npos ? std::string::npos : slash - i);
        if (!seg.empty() && seg != ".") {
            if (!out.empty()) out.push_back('/');
            out += seg;
        } else if (out.empty() && i == 0 && slash != std::string::npos) {
            out = "/";
        }
        if (slash == std::string::npos) break;
        i = slash + 1;
    }
    if (out.empty() && !s.empty() && s.front() == '/') out = "/";
    return out;
}

inline bool detached_path_plausible(const std::string& raw) {
    if (trim_of(raw).empty() || has_control_chars_of(raw)) return false;
    // Concrete paths only: a ".." segment in a detached hand-off path
    // is a traversal smell, never a legitimate parent-provided path.
    std::string s = raw;
    for (char& c : s)
        if (c == '\\') c = '/';
    size_t pos = 0;
    while (pos <= s.size()) {
        size_t slash = s.find('/', pos);
        std::string seg = s.substr(
            pos, slash == std::string::npos ? std::string::npos : slash - pos);
        if (seg == "..") return false;
        if (slash == std::string::npos) break;
        pos = slash + 1;
    }
    return true;
}

inline bool parse_pid_token(const std::string& raw, std::uint32_t& out) {
    if (raw.empty() || raw.size() > 10) return false;
    std::uint64_t v = 0;
    for (char c : raw) {
        if (c < '0' || c > '9') return false;
        v = v * 10 + std::uint64_t(c - '0');
        if (v > 0xFFFFFFFFull) return false;
    }
    if (v == 0) return false; // pid 0 is never a process to wait on
    out = std::uint32_t(v);
    return true;
}

inline bool valid_sha256_hex(const std::string& raw, std::string& normalized) {
    std::string s = trim_of(raw);
    if (s.size() != 64) return false;
    for (char c : s) {
        bool ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
                  (c >= 'A' && c <= 'F');
        if (!ok) return false;
    }
    normalized = lower_ascii_of(s);
    return true;
}

} // namespace detail

// Parses detached argv tokens EXCLUDING the program name. Unknown,
// duplicate, valueless or missing flags reject; every path must be
// present/absurd-free and all five paths pairwise distinct under
// Windows path equality (case/slash/dot-segment insensitive), so a
// staged zip, rollback backups or health db can never alias the
// target exe the rename will replace.
inline DetachedArgs parse_detached_argv(
        const std::vector<std::string>& argv) {
    DetachedArgs a;
    auto reject = [&](DetachedReject r, const std::string& flag = "") {
        a.ok = false;
        a.reason = r;
        a.failed_flag = flag;
        return a;
    };
    bool have_pid = false, have_staged = false, have_target = false;
    bool have_bexe = false, have_bdb = false, have_hdb = false;
    std::string pid_token;
    for (size_t i = 0; i < argv.size(); ++i) {
        const std::string& tok = argv[i];
        bool* seen = nullptr;
        std::string* dst = nullptr;
        if (tok == "--pid") { seen = &have_pid; dst = &pid_token; }
        else if (tok == "--staged") { seen = &have_staged; dst = &a.staged_path; }
        else if (tok == "--target") { seen = &have_target; dst = &a.target_exe; }
        else if (tok == "--backup-exe") { seen = &have_bexe; dst = &a.backup_exe; }
        else if (tok == "--backup-db") { seen = &have_bdb; dst = &a.backup_db; }
        else if (tok == "--health-db") { seen = &have_hdb; dst = &a.health_db; }
        else return reject(DetachedReject::unknown_flag, tok);
        if (*seen) return reject(DetachedReject::duplicate_flag, tok);
        *seen = true;
        if (i + 1 >= argv.size() || argv[i + 1].rfind("--", 0) == 0)
            return reject(DetachedReject::missing_value, tok);
        *dst = argv[++i];
    }
    if (!have_pid) return reject(DetachedReject::missing_required, "--pid");
    if (!have_staged) return reject(DetachedReject::missing_required, "--staged");
    if (!have_target) return reject(DetachedReject::missing_required, "--target");
    if (!have_bexe) return reject(DetachedReject::missing_required, "--backup-exe");
    if (!have_bdb) return reject(DetachedReject::missing_required, "--backup-db");
    if (!have_hdb) return reject(DetachedReject::missing_required, "--health-db");
    if (!detail::parse_pid_token(pid_token, a.pid))
        return reject(DetachedReject::invalid_pid, "--pid");
    struct NamedPath { const char* flag; const std::string* value; bool exe; };
    const NamedPath paths[] = {
        {"--staged", &a.staged_path, false},
        {"--target", &a.target_exe, true},
        {"--backup-exe", &a.backup_exe, true},
        {"--backup-db", &a.backup_db, false},
        {"--health-db", &a.health_db, false},
    };
    for (const NamedPath& p : paths) {
        if (!detail::detached_path_plausible(*p.value))
            return reject(DetachedReject::invalid_path, p.flag);
        if (p.exe && !valid_exe_basename(entry_basename_of(
                         // basename over both separators for this check
                         [&] {
                             std::string s = *p.value;
                             for (char& c : s)
                                 if (c == '\\') c = '/';
                             return s;
                         }())))
            return reject(DetachedReject::invalid_path, p.flag);
    }
    for (size_t i = 0; i < 5; ++i) {
        for (size_t j = i + 1; j < 5; ++j) {
            if (detail::windows_path_key(*paths[i].value) ==
                detail::windows_path_key(*paths[j].value))
                return reject(DetachedReject::path_collision, paths[j].flag);
        }
    }
    a.ok = true;
    a.reason = DetachedReject::none;
    return a;
}

enum class DetachedStepKind {
    wait_for_pid_exit,
    verify_staged_hash,
    require_parent_backups,
    extract_payload_exe,
    rename_into_place,
    health_self_test,
    rollback_on_failure,
};

inline const char* to_string(DetachedStepKind k) {
    switch (k) {
        case DetachedStepKind::wait_for_pid_exit: return "wait_for_pid_exit";
        case DetachedStepKind::verify_staged_hash: return "verify_staged_hash";
        case DetachedStepKind::require_parent_backups:
            return "require_parent_backups";
        case DetachedStepKind::extract_payload_exe: return "extract_payload_exe";
        case DetachedStepKind::rename_into_place: return "rename_into_place";
        case DetachedStepKind::health_self_test: return "health_self_test";
        case DetachedStepKind::rollback_on_failure: return "rollback_on_failure";
    }
    return "unknown";
}

struct DetachedStep {
    DetachedStepKind kind = DetachedStepKind::wait_for_pid_exit;
    std::string target; // pid / staged path / backup path / exe basename...
    std::vector<std::string> preconditions;
    bool rollback_only = false; // run only after rename/health failure
};

struct DetachedPlanInput {
    DetachedArgs args; // must come from parse_detached_argv()
    std::string expected_staged_sha256; // manifest hash of the .zip
    std::string payload_exe_basename = "MyDM.exe";
    // Parent fact: the (elevated) parent already produced known-good
    // exe+db backups at --backup-exe/--backup-db BEFORE launching the
    // detached updater (mirrors the Python flow, where backup_data()
    // runs inside the detached process before the swap -- the native
    // shape moves that duty to the parent, so the plan refuses
    // outright when the fact is not asserted).
    bool backups_already_done_by_parent = false;
};

struct DetachedPlan {
    bool allowed = false;
    DetachedReject reason = DetachedReject::invalid_args;
    std::vector<DetachedStep> steps; // empty unless allowed
    DetachedArgs args;
    std::string expected_staged_sha256; // normalized
    std::string payload_exe_basename;
};

// Pure step-order plan. A refused plan carries zero steps. The step
// order is exactly: wait pid -> verify staged hash fact -> parent
// backups present -> extract payload -> rename -> health self-test,
// with rollback_on_failure last (rollback_only=true). An executor
// (future main.cpp detached entry point, or an updater_service
// callback adapter) supplies the measured facts each step's
// preconditions name; this builder measures nothing.
inline DetachedPlan build_detached_plan(const DetachedPlanInput& in) {
    DetachedPlan p;
    p.args = in.args;
    p.payload_exe_basename = in.payload_exe_basename;
    auto refuse = [&](DetachedReject r) {
        p.allowed = false;
        p.reason = r;
        p.steps.clear();
        return p;
    };
    if (!in.args.ok) return refuse(in.args.reason != DetachedReject::none
                                       ? in.args.reason
                                       : DetachedReject::invalid_args);
    std::string sha;
    if (!detail::valid_sha256_hex(in.expected_staged_sha256, sha))
        return refuse(DetachedReject::invalid_staged_hash);
    p.expected_staged_sha256 = sha;
    if (!valid_exe_basename(in.payload_exe_basename))
        return refuse(DetachedReject::invalid_payload_name);
    if (!in.backups_already_done_by_parent)
        return refuse(DetachedReject::backups_not_done);
    auto step = [&](DetachedStepKind kind, std::string target,
                    std::vector<std::string> pre, bool rollback_only = false) {
        DetachedStep s;
        s.kind = kind;
        s.target = std::move(target);
        s.preconditions = std::move(pre);
        s.rollback_only = rollback_only;
        p.steps.push_back(std::move(s));
    };
    step(DetachedStepKind::wait_for_pid_exit, std::to_string(in.args.pid),
         {"pid_positive", "app_process_exited_before_rename"});
    step(DetachedStepKind::verify_staged_hash, in.args.staged_path,
         {"staged_package_exists", "measured_size_and_sha256_match_manifest"});
    step(DetachedStepKind::require_parent_backups, in.args.backup_exe,
         {"parent_backups_already_done", "backup_exe_present",
          "backup_db_present"});
    step(DetachedStepKind::extract_payload_exe, in.payload_exe_basename,
         {"hash_verified", "zip_structure_validated", "payload_unique",
          "extracted_crc_verified"});
    step(DetachedStepKind::rename_into_place, in.args.target_exe,
         {"app_process_exited_before_rename", "parent_backups_present",
          "extracted_payload_present", "rename_not_overwrite_running_exe"});
    step(DetachedStepKind::health_self_test, in.args.health_db,
         {"renamed_into_place", "exe_launch_checked_and_passed",
          "self_test_checked_and_passed", "db_open_checked_and_opens"});
    step(DetachedStepKind::rollback_on_failure, in.args.backup_db,
         {"install_or_health_failed", "backup_exe_present",
          "backup_db_present"},
         /*rollback_only=*/true);
    p.allowed = true;
    p.reason = DetachedReject::none;
    return p;
}

// ---------------------------------------------------------------------------
// Integration notes (documented; NOT performed by this header)
// ---------------------------------------------------------------------------
// native/build.ps1: today links -lcomctl32 -lcomdlg32 -lwinhttp
// -lshell32 -lole32 -lgdi32 -lws2_32 -lbcrypt -ldwmapi (line 33).
//  * Default build (this header): NO new libraries needed -- the
//    native RFC 1951 inflate decoder above is the default callback
//    (default_decompress_callback() == &native_inflate_callback).
//    MYDM_ZIP_HAVE_ZLIB / -lz are NOT required for production DEFLATE
//    (the libz callback remains only as an opt-in alternative seam).
//  * updater_service integration additionally needs the already-
//    documented -lwintrust -lcrypt32 (updater_service.h header
//    comment); this header adds nothing to that list.
// updater_service.h run_update_check(): after verify_staged() passes
// and the final StagedPlan/checklist allow (after the
// stage_verified_package advance, before backup steps), extract the
// payload: extract_payload_to_file(staged_zip, "MyDM.exe",
// <staging payload exe path>, opts-with-callback, selected). On
// failure delete the staged zip + partial payload and return a
// failed ServiceResult BEFORE any backup/rename side effect. Then
// point the existing install rename at the extracted payload file
// instead of staging_path. The stub-exe tests keep working only if
// the service keeps a non-zip seam for them -- production wiring
// must treat a non-zip staged file as verification/extraction
// failure, not rename it.
// main.cpp detached wiring (future): parse the platform argv with
// parse_detached_argv(), build_detached_plan() with the parent's
// hash/basename/backups facts, then execute steps in order (wait
// via the existing OpenProcess/WaitForSingleObject pattern,
// BCrypt hash fact, extract_payload_to_file(), MoveFileExW rename,
// `--self-test <health-db>` health launch, rollback copies from
// --backup-exe/--backup-db on failure). Elevation stays the
// parent's ShellExecuteEx "runas" duty (app/updater.py:184-195);
// the detached process itself never re-elevates.

} // namespace zip_extract
