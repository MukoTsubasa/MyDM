// S10b: pure path helpers for adopting a file Explorer moved during a drag.
//
// Python app/windows_drag.py tracks a dragged file through an open handle and
// only trusts a relocation when the recorded source is gone AND the handle's
// current path is a different existing file. A copy leaves the source in
// place, and a handle that cannot be resolved is never guessed into a new
// location. These helpers keep that decision filesystem-free so it can be
// unit-tested; main.cpp supplies the existence checks.
#pragma once

#include <cwctype>
#include <optional>
#include <string>

namespace file_relocation {

// GetFinalPathNameByHandleW returns extended-length paths. Python strips
// exactly these two prefixes (app/windows_drag.py FileLocation.current_path).
inline std::wstring strip_extended_prefix(std::wstring path) {
    constexpr const wchar_t* kUnc = L"\\\\?\\UNC\\";
    constexpr const wchar_t* kLocal = L"\\\\?\\";
    if (path.rfind(kUnc, 0) == 0) return L"\\\\" + path.substr(8);
    if (path.rfind(kLocal, 0) == 0) return path.substr(4);
    return path;
}

// Comparison identity for Windows paths: os.path.normcase(os.path.abspath())
// semantics without touching the filesystem - extended prefix stripped,
// forward slashes folded to backslashes, duplicate separators collapsed,
// trailing separator dropped and ASCII/Unicode simple case folded.
inline std::wstring normalized_key(const std::wstring& raw) {
    const std::wstring path = strip_extended_prefix(raw);
    std::wstring key;
    key.reserve(path.size());
    for (wchar_t ch : path) {
        if (ch == L'/') ch = L'\\';
        if (ch == L'\\' && !key.empty() && key.back() == L'\\') continue;
        key.push_back(static_cast<wchar_t>(std::towlower(ch)));
    }
    while (key.size() > 1 && key.back() == L'\\') key.pop_back();
    return key;
}

inline bool same_path(const std::wstring& a, const std::wstring& b) {
    return !a.empty() && !b.empty() && normalized_key(a) == normalized_key(b);
}

inline std::wstring filename_of(const std::wstring& path) {
    const size_t slash = path.find_last_of(L"\\/");
    return slash == std::wstring::npos ? path : path.substr(slash + 1);
}

inline std::wstring directory_of(const std::wstring& path) {
    const size_t slash = path.find_last_of(L"\\/");
    if (slash == std::wstring::npos) return L"";
    return path.substr(0, slash);
}

// Python windows_drag.relocated_path: only a vanished source and a different,
// existing handle path prove a move. Returns the adopted absolute path or
// nullopt when the drag was a copy, the handle is unresolved, or nothing
// changed.
inline std::optional<std::wstring> relocated_path(
    const std::wstring& source, const std::wstring& current,
    bool source_exists, bool current_is_file) {
    if (source_exists || current.empty() || !current_is_file)
        return std::nullopt;
    if (same_path(source, current)) return std::nullopt;
    return current;
}

// ---- Cross-volume finished-file move (Win32 error 17) ---------------------
// MoveFileExW without MOVEFILE_REPLACE_EXISTING is atomic but cannot move a
// file between volumes (ERROR_NOT_SAME_DEVICE = 17). The helper below keeps the
// same no-overwrite contract while allowing a verified copy+rename fallback:
// copy into a sibling temp in the DESTINATION directory, verify the size,
// flush, rename atomically (still refusing an existing target), then delete
// the source. On any failure the temp copy is removed and the source partial
// is left intact. The orchestration is a pure template over an Ops policy so
// the decision path is unit-testable without two real volumes; main.cpp
// supplies the Win32 Ops.

enum class MoveErrorClass { none, cross_volume, disk_full, io };

// ERROR_NOT_SAME_DEVICE -> cross_volume; ERROR_DISK_FULL (112) and
// ERROR_HANDLE_DISK_FULL (39) -> disk_full; everything else -> io.
inline MoveErrorClass classify_move_error(unsigned long error) {
    if (error == 0) return MoveErrorClass::none;
    if (error == 17) return MoveErrorClass::cross_volume;
    if (error == 39 || error == 112) return MoveErrorClass::disk_full;
    return MoveErrorClass::io;
}

// Destination-directory sibling used for the copy. Attempt 0 is
// "<dst>.mydm-tmp"; later attempts add an index so an existing file is never
// clobbered.
inline std::wstring temp_sibling(const std::wstring& dst, unsigned attempt) {
    std::wstring name = dst + L".mydm-tmp";
    if (attempt) name += L"-" + std::to_wstring(attempt);
    return name;
}

enum class MoveResult { moved, copied, failed };

struct MoveReport {
    MoveResult result = MoveResult::failed;
    MoveErrorClass error = MoveErrorClass::io;
    bool source_kept = true;  // the partial is intact after a failure
    bool temp_left = false;   // a stray temp copy remained (should be false)
    unsigned long win32_error = 0;
};

// Ops contract (main.cpp's Win32MoveOps satisfies it):
//   bool move(src, dst)           -- MoveFileExW(src, dst, 0): never overwrites
//   bool copy(src, dst)           -- CopyFileExW(..., COPY_FILE_FAIL_IF_EXISTS)
//   bool flush(path)              -- FlushFileBuffers on the fresh copy
//   bool exists(path)
//   unsigned long long size(path) -- 0 when unavailable
//   bool remove(path)
//   unsigned long last_error()
template <typename Ops>
MoveReport move_across_volumes(const std::wstring& src, const std::wstring& dst,
                               Ops& ops) {
    MoveReport report;
    if (src.empty() || dst.empty()) return report;
    if (ops.move(src, dst)) {  // same-volume fast path, atomic, no overwrite
        report.result = MoveResult::moved;
        report.error = MoveErrorClass::none;
        report.source_kept = false;
        return report;
    }
    report.win32_error = ops.last_error();
    report.error = classify_move_error(report.win32_error);
    if (report.error != MoveErrorClass::cross_volume) return report;

    const unsigned long long source_size = ops.size(src);
    std::wstring temp;
    for (unsigned attempt = 0; attempt < 1000; ++attempt) {
        temp = temp_sibling(dst, attempt);
        if (!ops.exists(temp)) break;
    }
    if (temp.empty() || ops.exists(temp)) {
        report.error = MoveErrorClass::io;
        return report;
    }
    auto cleanup_temp = [&] {
        if (ops.exists(temp)) ops.remove(temp);
        report.temp_left = ops.exists(temp);
    };

    if (!ops.copy(src, temp)) {
        report.win32_error = ops.last_error();
        report.error = classify_move_error(report.win32_error);
        cleanup_temp();
        return report;  // source intact
    }
    const unsigned long long copied = ops.size(temp);
    if (!ops.flush(temp) || (source_size > 0 && copied != source_size)) {
        report.error = MoveErrorClass::io;
        cleanup_temp();
        return report;  // source intact
    }
    if (!ops.move(temp, dst)) {  // same volume, atomic, still no-overwrite
        report.win32_error = ops.last_error();
        report.error = classify_move_error(report.win32_error);
        cleanup_temp();
        return report;  // source intact, destination untouched
    }
    // Published. Removing the source is best-effort cleanup: the destination
    // is the finished file either way, so a leftover partial is reported, not
    // failed (mirrors publish_completed_partial's identical-copy cleanup).
    report.result = MoveResult::copied;
    report.error = MoveErrorClass::none;
    report.source_kept = !ops.remove(src);
    return report;
}

// Bounded user-facing text. Never includes a path.
inline std::wstring move_failure_message(MoveErrorClass error,
                                         unsigned long win32_error) {
    if (error == MoveErrorClass::disk_full) return L"not enough free disk space";
    return L"could not move the finished file into place (error " +
           std::to_wstring(win32_error) + L")";
}

inline const wchar_t* move_error_code(MoveErrorClass error) {
    return error == MoveErrorClass::disk_full ? L"DISK" : L"IO";
}

}  // namespace file_relocation
