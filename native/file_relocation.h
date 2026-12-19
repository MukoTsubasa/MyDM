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

}  // namespace file_relocation
