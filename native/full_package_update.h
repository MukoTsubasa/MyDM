#pragma once
// Full-package updater transaction: validated ZIP -> sibling staging tree ->
// directory-rename swap -> health self-test -> rollback of the entire old tree.
//
// Native translation of old-python-build/tools/mydm_updater.py
// swap_install()/rollback(), kept separate from the legacy exe-only path in
// detached_updater_main.cpp so that mode and its exit codes stay unchanged.
//
// The archive is opened once with GENERIC_READ and FILE_SHARE_READ only and
// that handle is held through hashing and extraction, so no writer or deleter
// can change it in between. It is extracted into a NEW unique sibling
// directory on the installation volume. The previous installation is
// preserved by a directory rename and is never deleted on success.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "zip_extract.h"
#include "json.h"
#include "managed_files.h"
#include "install_identity.h"

#include <algorithm>
#include <cstdint>
#include <cwctype>
#include <filesystem>
#include <fstream>
#include <functional>
#include <stdexcept>
#include <string>
#include <vector>

namespace full_package_update {

namespace fs = std::filesystem;
using Path = fs::path;
using Text = std::wstring;

constexpr int kOk = 0;
constexpr int kRefused = 3;
constexpr int kPidWait = 4;
constexpr int kHash = 5;
constexpr int kBackups = 6;
constexpr int kExtract = 7;
constexpr int kSwap = 8;
constexpr int kHealth = 9;
constexpr int kRollback = 10;
constexpr int kIo = 11;

struct Request {
    Path install, target, staged, backupExe, backupDb, healthDb, database;
    Text expectedVersion, expectedSha256;
    DWORD pid = 0, waitTimeoutMs = 120000, healthTimeoutMs = 30000;
    bool restart = false;
    std::function<bool(HANDLE, std::string&)> hash; // hashes the open archive
    std::function<bool(const Path&, const Path&, DWORD, DWORD&)> health;
};

inline bool localPath(const Path& path) {
    return path.is_absolute() && path.root_name().native().size() == 2;
}
inline bool samePath(const Path& a, const Path& b) {
    return !_wcsicmp(a.lexically_normal().c_str(), b.lexically_normal().c_str());
}
inline Text keyOf(const Path& path) {
    Text s = path.lexically_normal().wstring();
    for (auto& c : s) if (c == L'/') c = L'\\';
    while (s.size() > 3 && s.back() == L'\\') s.pop_back();
    for (auto& c : s) c = wchar_t(::towlower(c));
    return s;
}
inline bool overlap(const Path& a, const Path& b) {
    Text x = keyOf(a), y = keyOf(b);
    auto within = [](const Text& child, const Text& parent) {
        return child.size() > parent.size() &&
               !_wcsnicmp(child.c_str(), parent.c_str(), parent.size()) &&
               child[parent.size()] == L'\\';
    };
    return x == y || within(x, y) || within(y, x);
}
// Reject reparse points on every existing component (links/junctions).
inline bool cleanPath(const Path& path) {
    Path current = path.root_path();
    for (const auto& part : path) {
        if (part == path.root_name() || part == path.root_directory()) continue;
        current /= part;
        DWORD attributes = GetFileAttributesW(current.c_str());
        if (attributes != INVALID_FILE_ATTRIBUTES &&
                (attributes & FILE_ATTRIBUTE_REPARSE_POINT))
            return false;
    }
    return true;
}
inline bool nonemptyFile(const Path& path) {
    std::error_code ec;
    return fs::is_regular_file(path, ec) && fs::file_size(path, ec) > 0;
}
inline Json readJson(const Path& path) {
    std::error_code ec;
    if (!fs::is_regular_file(path, ec) || fs::file_size(path, ec) > 65536) return {};
    std::ifstream in(path, std::ios::binary);
    std::string data((std::istreambuf_iterator<char>(in)), {});
    Json obj;
    return JsonParser(data).parse(obj) ? obj : Json{};
}
inline bool nativeMarker(const Json& record) {
    return record.string("product") == "MyDM" &&
           record.string("edition") == "native-preview" &&
           record.string("channel") == "beta";
}
inline bool versionText(const Text& version) {
    int dots = 0;
    bool digit = false;
    for (auto c : version) {
        if (c == L'.') {
            if (!digit || ++dots > 2) return false;
            digit = false;
        } else if (c >= L'0' && c <= L'9') {
            digit = true;
        } else return false;
    }
    return dots == 2 && digit;
}
inline Path uniqueSibling(const Path& base, const wchar_t* tag) {
    for (int i = 0;; ++i) {
        Path candidate = base.parent_path() /
            (base.filename().wstring() + tag + std::to_wstring(GetCurrentProcessId()) +
             L"-" + std::to_wstring(GetTickCount64()) + L"-" + std::to_wstring(i));
        if (!fs::exists(candidate)) return candidate;
    }
}
inline void removeTree(const Path& path) {
    std::error_code ec;
    fs::remove_all(path, ec);
}
inline bool waitPid(DWORD pid, DWORD timeout) {
    if (pid == 0) return false;
    HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (!process) return GetLastError() == ERROR_INVALID_PARAMETER;
    DWORD waited = WaitForSingleObject(process, timeout);
    CloseHandle(process);
    return waited == WAIT_OBJECT_0;
}
inline Path modulePath() {
    std::wstring buffer(32768, L'\0');
    DWORD length = GetModuleFileNameW(nullptr, buffer.data(), DWORD(buffer.size()));
    buffer.resize(length);
    return buffer;
}
inline bool startApp(const Path& exe, const Path& dir, std::string& detail) {
    Text command = L"\"" + exe.wstring() + L"\"";
    STARTUPINFOW startup{sizeof(startup)};
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, FALSE,
                        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, nullptr,
                        dir.c_str(), &startup, &process)) {
        detail = "cannot start " + zip_extract::wide_to_utf8_of(exe.wstring()) +
                 " (win32=" + std::to_string(GetLastError()) + ")";
        return false;
    }
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    return true;
}
// Managed payload members. Mirrors native/setup_engine.h files() with the
// final updater name; setup is out of scope this pass, so the list is
// duplicated rather than shared.
inline std::vector<Path> requiredFiles() { return managed_files::list(); }
inline bool treeClean(const Path& root) {
    std::error_code ec;
    for (fs::recursive_directory_iterator it(root, fs::directory_options::none), end;
         it != end; it.increment(ec)) {
        if (ec) return false;
        DWORD attributes = GetFileAttributesW(it->path().c_str());
        if (attributes == INVALID_FILE_ATTRIBUTES ||
                (attributes & FILE_ATTRIBUTE_REPARSE_POINT))
            return false;
    }
    return true;
}

inline int run(const Request& req, std::string& detail) {
    auto refuse = [&](const char* message) {
        detail = message;
        return kRefused;
    };
    const Path install = req.install.lexically_normal();
    const Path target = req.target.lexically_normal();
    const Path staged = req.staged.lexically_normal();
    const Path backupExe = req.backupExe.lexically_normal();
    const Path backupDb = req.backupDb.lexically_normal();
    const Path healthDb = req.healthDb.lexically_normal();
    const Path database = req.database.lexically_normal();

    if (!localPath(install) || !cleanPath(install) || !fs::is_directory(install))
        return refuse("invalid installation folder");
    if (!samePath(target, install / L"MyDM.exe") || !fs::is_regular_file(target) ||
            !cleanPath(target) || !cleanPath(install / L"mydm-install.json"))
        return refuse("target must be MyDM.exe inside the installation");
    if (!versionText(req.expectedVersion))
        return refuse("invalid --full-package version");
    std::vector<Path> external{staged, backupExe, backupDb, healthDb};
    if (!database.empty()) external.push_back(database);
    for (const auto& path : external) {
        if (!localPath(path) || !cleanPath(path))
            return refuse("unsafe external path");
        if (overlap(path, install))
            return refuse("external path overlaps the installation");
    }
    for (size_t i = 0; i < external.size(); ++i)
        for (size_t j = i + 1; j < external.size(); ++j)
            if (overlap(external[i], external[j]))
                return refuse("external paths overlap each other");
    if (overlap(modulePath().parent_path(), install))
        return refuse("the updater must run from outside the installation");
    auto targetIdentity = install_identity::read(install / L"MyDM.exe");
    if (!install_identity::native(targetIdentity))
        return refuse("the installation has no valid embedded MyDM identity");

    if (!waitPid(req.pid, req.waitTimeoutMs)) {
        detail = "pid did not exit";
        return kPidWait;
    }
    if (!req.hash) return refuse("no hash provider");
    // This handle denies write/delete sharing for the whole transaction.
    HANDLE archive = CreateFileW(staged.c_str(), GENERIC_READ, FILE_SHARE_READ,
                                 nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (archive == INVALID_HANDLE_VALUE) {
        detail = "cannot open the staged package";
        return kHash;
    }
    struct CloseAtEnd {
        HANDLE handle;
        ~CloseAtEnd() { if (handle != INVALID_HANDLE_VALUE) CloseHandle(handle); }
    } close_archive{archive};
    SetFilePointer(archive, 0, nullptr, FILE_BEGIN);
    std::string measured;
    if (!req.hash(archive, measured)) {
        detail = "cannot hash the staged package";
        return kHash;
    }
    Text expected = req.expectedSha256;
    for (auto& c : expected) c = wchar_t(::towlower(c));
    if (expected.size() != 64 ||
            std::string(expected.begin(), expected.end()) != measured) {
        detail = "staged SHA-256 mismatch";
        return kHash;
    }
    if (!nonemptyFile(backupExe) || !nonemptyFile(backupDb)) {
        detail = "parent backups are missing";
        return kBackups;
    }

    // Atomically claim a NEW sibling directory on the installation volume.
    Path staging;
    for (;;) {
        staging = uniqueSibling(install, L".update-");
        if (CreateDirectoryW(staging.c_str(), nullptr)) break;
        if (GetLastError() != ERROR_ALREADY_EXISTS) {
            detail = "cannot create the staging folder";
            return kIo;
        }
    }
    zip_extract::ExtractOptions options;
    options.use_default_decompress = true;
    zip_extract::ExtractResult extracted =
        zip_extract::extract_zip(staged.wstring(), staging.wstring(), options);
    if (!extracted.ok) {
        detail = std::string("extract: ") + zip_extract::to_string(extracted.reason) +
                 " entry=" + extracted.entry;
        removeTree(staging);
        return kExtract;
    }
    if (!treeClean(staging)) {
        detail = "package contains a linked entry";
        removeTree(staging);
        return kExtract;
    }
    std::vector<Path> found;
    {
        std::error_code ec;
        for (fs::recursive_directory_iterator it(staging, fs::directory_options::none), end;
             it != end; it.increment(ec)) {
            if (ec) { found.clear(); break; }
            if (it->is_directory()) continue;
            if (!it->is_regular_file()) { found.clear(); break; }
            found.push_back(fs::relative(it->path(), staging));
        }
    }
    auto required = requiredFiles();
    bool complete = found.size() == required.size();
    for (const auto& name : required) {
        std::error_code ec;
        complete = complete && fs::is_regular_file(staging / name, ec) &&
                   fs::file_size(staging / name, ec) > 0;
    }
    if (!complete) {
        detail = "incomplete package: expected exactly " +
                 std::to_string(required.size()) + " managed files";
        removeTree(staging);
        return kExtract;
    }
    auto packageIdentity = install_identity::read(staging / L"MyDM.exe");
    if (!install_identity::native(packageIdentity) ||
            packageIdentity.version != req.expectedVersion ||
            !install_identity::validExtensionId(packageIdentity.extensionId)) {
        detail = "package identity/version does not match --full-package";
        removeTree(staging);
        return kRefused;
    }

    // Swap by directory rename. The old tree (extensions, marker, unrelated
    // files) stays intact in a sibling backup.
    Path backup = uniqueSibling(install, L".backup-");
    if (!MoveFileExW(install.c_str(), backup.c_str(), 0)) {
        detail = "cannot move the old installation aside";
        removeTree(staging);
        return kSwap;
    }
    if (!MoveFileExW(staging.c_str(), install.c_str(), 0)) {
        bool restored = MoveFileExW(backup.c_str(), install.c_str(), 0) != 0;
        removeTree(staging);
        detail = restored ? "cannot move the new package into place"
                          : "cannot restore the old installation";
        return restored ? kSwap : kRollback;
    }
    // staging was renamed away: never remove the path afterwards.
    bool restored_once = false;
    auto restoreOld = [&]() -> bool {
        if (restored_once) return true;
        Path discard = uniqueSibling(install, L".failed-");
        bool moved = MoveFileExW(install.c_str(), discard.c_str(), 0) != 0;
        if (!moved) return false;
        if (!MoveFileExW(backup.c_str(), install.c_str(), 0)) return false;
        removeTree(discard); // only after the old tree is back in place
        restored_once = true;
        return true;
    };
    try {
        DWORD code = 0;
        bool healthy = req.health && req.health(install / L"MyDM.exe", healthDb,
                                               req.healthTimeoutMs, code);
        if (!healthy) {
            bool restored = restoreOld();
            detail = "health self-test failed (exit " + std::to_string(code) + ")";
            if (restored && req.restart) {
                std::string ignored;
                if (!startApp(install / L"MyDM.exe", install, ignored))
                    detail += "; restart of the restored app failed";
            }
            if (!restored) {
                detail += "; rollback failed";
                return kRollback;
            }
            return kHealth;
        }
        if (req.restart) {
            std::string restartDetail;
            if (!startApp(install / L"MyDM.exe", install, restartDetail)) {
                bool restored = restoreOld();
                detail = "restart failed: " + restartDetail;
                if (!restored) {
                    detail += "; rollback failed";
                    return kRollback;
                }
                return kIo;
            }
        }
    } catch (...) {
        bool restored = restoreOld();
        detail = "exception after swap";
        if (!restored) detail += "; rollback failed";
        return restored ? kIo : kRollback;
    }
    detail = "updated and healthy; previous tree kept at " +
             zip_extract::wide_to_utf8_of(backup.wstring());
    return kOk;
}

} // namespace full_package_update
