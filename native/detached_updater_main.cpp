// Standalone detached updater entry point (MyDMDetachedUpdater).
//
// This is the process the (elevated) parent launches to finish an
// update after the running app exits -- the native counterpart of
// tools/mydm_updater.py main(). Elevation is the PARENT's job only:
// the parent requests UAC (ShellExecuteExW "runas", mirroring
// app/updater.py launch() lines 167-195) BEFORE the app closes, and
// this process never re-elevates; it assumes it already runs with
// whatever rights the parent obtained.
//
// Core argv (parsed strictly by zip_extract::parse_detached_argv):
//   --pid <pid> --staged <zip> --target <exe> --backup-exe <path>
//   --backup-db <path> --health-db <path>
// All six flags are required exactly once by parse_detached_argv().
// This standalone adds four OPTIONAL wrapper flags of its own, which
// are stripped before parse_detached_argv() sees the rest (the core
// parser stays unchanged):
//   --sha256 <64-hex>      expected SHA-256 of the staged zip. The
//                          plan builder requires this hash fact; a
//                          missing/invalid value refuses the plan.
//   --payload <name.exe>   payload entry basename to extract.
//                          Default: the target exe's basename.
//   --target-db <path>     live db path restored from --backup-db on
//                          rollback. The core argv carries no live-db
//                          path, so without this flag db rollback is
//                          skipped (exe rollback still happens) and
//                          that fact is printed on stderr.
//   --wait-timeout-ms <n>  pid-exit wait budget (default 120000).
//   --health-timeout-ms <n> --self-test budget (default 30000).
//
// Execution follows zip_extract::build_detached_plan() step order
// exactly (steps are dispatched from the plan, not hard-coded):
//   wait_for_pid_exit -> verify_staged_hash -> require_parent_backups
//   -> extract_payload_exe -> rename_into_place -> health_self_test
//   -> rollback_on_failure (only on rename/health failure)
// Pre-rename failures (wait/hash/backups/extract) change nothing on
// disk besides a deleted partial payload, so they do not roll back:
// the target exe/db are still the untouched originals. Rename and
// health failures roll back by copying --backup-exe over --target
// and (when --target-db was given) --backup-db over --target-db.
//
// Exit codes (distinct per failure class):
//   0  success (renamed + health passed)
//   2  usage: parse_detached_argv rejected the core argv
//   3  plan refused (e.g. missing/invalid --sha256, invalid payload)
//   4  pid did not exit within the wait budget
//   5  staged zip SHA-256 measurement/mismatch
//   6  required parent backup missing/empty
//   7  payload extraction failed (zip disabled/unreadable/corrupt)
//   8  rename of extracted payload into place failed (rolled back)
//   9  health --self-test failed (rolled back)
//   10 rollback itself failed
//   11 other I/O failure
//
// Build (standalone; see report for the exact line):
//   zig c++ -std=c++17 -O2 -I native native/detached_updater_main.cpp
//       -o native/out/MyDMDetachedUpdater.exe -municode -lbcrypt
// No other import libs: zip_extract.h's native inflate decoder is
// header-only, BCrypt is the only extra library.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <bcrypt.h>

#include "zip_extract.h"
#include "full_package_update.h"
#ifdef MYDM_UPDATER_TEST_HANDOFF
#include "update_handoff.h"
#endif

#include <cstdint>
#include <filesystem>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

namespace {

enum DetachedExit {
    kOk = 0,
    kUsage = 2,
    kPlanRefused = 3,
    kPidWait = 4,
    kStagedHash = 5,
    kBackupsMissing = 6,
    kExtract = 7,
    kRename = 8,
    kHealth = 9,
    kRollbackFailed = 10,
    kIo = 11,
};

std::wstring utf8w(const std::string& s) {
    return zip_extract::utf8_to_wide_lenient(s);
}
std::string wide8(const std::wstring& s) {
    return zip_extract::wide_to_utf8_of(s);
}

bool file_present_nonempty(const std::wstring& path) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size{};
    bool ok = GetFileSizeEx(h, &size) != 0 && size.QuadPart > 0;
    CloseHandle(h);
    return ok;
}

bool ensure_parent_w(const std::wstring& path) {
    size_t slash = path.find_last_of(L"/\\");
    if (slash == std::wstring::npos) return true;
    std::wstring dir = path.substr(0, slash);
    if (dir.empty()) return true;
    // Reuse zip_extract's directory creation (parent-recursive).
    return zip_extract::detail::ensure_directory_w(dir);
}

// Overwrite-copy (dest may already exist, unlike CopyFileW/FALSE).
bool copy_overwrite_w(const std::wstring& src, const std::wstring& dest) {
    if (!ensure_parent_w(dest)) return false;
    HANDLE in = CreateFileW(src.c_str(), GENERIC_READ,
                            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                            nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (in == INVALID_HANDLE_VALUE) return false;
    HANDLE out = CreateFileW(dest.c_str(), GENERIC_WRITE, 0, nullptr,
                             CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (out == INVALID_HANDLE_VALUE) { CloseHandle(in); return false; }
    bool ok = true;
    std::vector<unsigned char> buf(64 * 1024);
    while (ok) {
        DWORD got = 0;
        if (!ReadFile(in, buf.data(), DWORD(buf.size()), &got, nullptr)) { ok = false; break; }
        if (got == 0) break;
        DWORD put = 0;
        if (!WriteFile(out, buf.data(), got, &put, nullptr) || put != got) ok = false;
    }
    if (ok && !FlushFileBuffers(out)) ok = false;
    CloseHandle(out);
    CloseHandle(in);
    if (!ok) DeleteFileW(dest.c_str());
    return ok;
}

bool sha256_handle_w(HANDLE file, std::string& hex_out) {
    hex_out.clear();
    if (!file || file == INVALID_HANDLE_VALUE) return false;
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    bool ok = BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM,
                                          nullptr, 0) == 0 &&
              BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) == 0;
    std::vector<unsigned char> buf(64 * 1024);
    while (ok) {
        DWORD got = 0;
        if (!ReadFile(file, buf.data(), DWORD(buf.size()), &got, nullptr)) { ok = false; break; }
        if (got == 0) break;
        if (BCryptHashData(hash, buf.data(), got, 0) != 0) { ok = false; break; }
    }
    unsigned char digest[32];
    if (ok) ok = BCryptFinishHash(hash, digest, sizeof(digest), 0) == 0;
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    if (!ok) return false;
    static const char* kHex = "0123456789abcdef";
    hex_out.resize(64);
    for (size_t i = 0; i < sizeof(digest); ++i) {
        hex_out[2 * i] = kHex[digest[i] >> 4];
        hex_out[2 * i + 1] = kHex[digest[i] & 0xf];
    }
    return true;
}
bool sha256_file_w(const std::wstring& path, std::string& hex_out) {
    hex_out.clear();
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    bool ok = BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM,
                                          nullptr, 0) == 0 &&
              BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) == 0;
    std::vector<unsigned char> buf(64 * 1024);
    while (ok) {
        DWORD got = 0;
        if (!ReadFile(file, buf.data(), DWORD(buf.size()), &got, nullptr)) { ok = false; break; }
        if (got == 0) break;
        if (BCryptHashData(hash, buf.data(), got, 0) != 0) { ok = false; break; }
    }
    unsigned char digest[32];
    if (ok) ok = BCryptFinishHash(hash, digest, sizeof(digest), 0) == 0;
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    CloseHandle(file);
    if (!ok) return false;
    static const char* kHex = "0123456789abcdef";
    hex_out.resize(64);
    for (size_t i = 0; i < sizeof(digest); ++i) {
        hex_out[2 * i] = kHex[digest[i] >> 4];
        hex_out[2 * i + 1] = kHex[digest[i] & 0xf];
    }
    return true;
}

bool wait_for_pid_exit_ms(DWORD pid, DWORD timeout_ms) {
    if (pid == 0) return false;
    HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, pid);
    if (!process) return GetLastError() == ERROR_INVALID_PARAMETER; // gone
    DWORD waited = WaitForSingleObject(process, timeout_ms);
    CloseHandle(process);
    return waited == WAIT_OBJECT_0;
}

std::string basename_of_any(const std::string& path) {
    std::string s = path;
    for (char& c : s)
        if (c == '\\') c = '/';
    size_t slash = s.find_last_of('/');
    return slash == std::string::npos ? s : s.substr(slash + 1);
}

bool parse_timeout_ms(const std::string& raw, DWORD& out) {
    if (raw.empty() || raw.size() > 9) return false;
    std::uint64_t v = 0;
    for (char c : raw) {
        if (c < '0' || c > '9') return false;
        v = v * 10 + std::uint64_t(c - '0');
    }
    if (v > 0x7FFFFFFFull) return false;
    out = DWORD(v);
    return true;
}

struct WrapperArgs {
    std::string sha256;      // may be empty -> plan will refuse
    std::string payload;     // may be empty -> target basename
    std::string target_db;   // may be empty -> db rollback skipped
    std::string full_package; // --full-package <expected-version>
    bool restart = false;
    DWORD wait_timeout_ms = 120000;
    DWORD health_timeout_ms = 30000;
    bool ok = true;
};

// Strips this standalone's optional flags; everything else is passed
// verbatim to zip_extract::parse_detached_argv(), the core parser.
WrapperArgs strip_wrapper_flags(const std::vector<std::string>& argv,
                                std::vector<std::string>& core) {
    WrapperArgs w;
    bool have_sha = false, have_payload = false, have_tdb = false, have_full = false;
    bool have_wait = false, have_health = false;
    for (size_t i = 0; i < argv.size(); ++i) {
        const std::string& tok = argv[i];
        std::string* dst = nullptr;
        bool* seen = nullptr;
        DWORD* timeout_dst = nullptr;
        if (tok == "--sha256") { dst = &w.sha256; seen = &have_sha; }
        else if (tok == "--payload") { dst = &w.payload; seen = &have_payload; }
        else if (tok == "--target-db") { dst = &w.target_db; seen = &have_tdb; }
        else if (tok == "--full-package") { dst = &w.full_package; seen = &have_full; }
        else if (tok == "--wait-timeout-ms") { timeout_dst = &w.wait_timeout_ms; seen = &have_wait; }
        else if (tok == "--health-timeout-ms") { timeout_dst = &w.health_timeout_ms; seen = &have_health; }
        else if (tok == "--restart") {
            if (w.restart) { w.ok = false; return w; }
            w.restart = true;
            continue;
        }
        else { core.push_back(tok); continue; }
        if (*seen || i + 1 >= argv.size() || argv[i + 1].rfind("--", 0) == 0) {
            w.ok = false;
            return w;
        }
        *seen = true;
        const std::string& val = argv[++i];
        if (timeout_dst) {
            if (!parse_timeout_ms(val, *timeout_dst)) { w.ok = false; return w; }
        } else {
            *dst = val;
        }
    }
    return w;
}

void note(const char* kind, const std::string& detail) {
    std::fprintf(stderr, "mydm-detached: %s %s\n", kind, detail.c_str());
}

bool run_health_self_test(const std::wstring& target_exe,
                          const std::wstring& health_db,
                          DWORD timeout_ms, DWORD& exit_code_out) {
    exit_code_out = 0;
    if (GetFileAttributesW(health_db.c_str()) != INVALID_FILE_ATTRIBUTES &&
            !DeleteFileW(health_db.c_str()))
        return false; // a locked stale db must not count as a fresh health result
    ensure_parent_w(health_db);
    std::wstring command = L"\"" + target_exe + L"\" --self-test \"" +
                           health_db + L"\"";
    std::vector<wchar_t> mutable_command(command.begin(), command.end());
    mutable_command.push_back(L'\0');
    std::wstring work_dir = target_exe.substr(0, target_exe.find_last_of(L"/\\"));
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    BOOL launched = CreateProcessW(nullptr, mutable_command.data(), nullptr,
                                   nullptr, FALSE, 0, nullptr,
                                   work_dir.empty() ? nullptr : work_dir.c_str(),
                                   &startup, &process);
    if (!launched) return false;
    DWORD waited = WaitForSingleObject(process.hProcess, timeout_ms);
    bool ok = false;
    if (waited == WAIT_OBJECT_0) {
        DWORD code = 0;
        GetExitCodeProcess(process.hProcess, &code);
        exit_code_out = code;
        ok = code == 0;
    } else {
        TerminateProcess(process.hProcess, 1);
        WaitForSingleObject(process.hProcess, 5000);
    }
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    if (!ok) return false;
    // Health also requires the self-test db to exist and be non-empty
    // (plain probe, mirroring updater_service's default db probe).
    return file_present_nonempty(health_db);
}

} // namespace

int wmain(int argc, wchar_t** argv) {
#ifdef MYDM_UPDATER_TEST_HANDOFF
    if (argc == 2 && !wcscmp(argv[1], L"--test-handoff")) {
        update_handoff::Input in;
        in.pid = 4242;
        in.helper = "C:\\Users\\u\\AppData\\Local\\MyDM\\updater\\MyDMUpdater.exe";
        in.target = "C:\\Program Files\\MyDM\\MyDM.exe";
        in.staged = "C:\\Users\\u\\AppData\\Local\\MyDM\\updates\\MyDM-1.1.0.zip";
        in.backupExe = "C:\\Users\\u\\AppData\\Local\\MyDM\\backups\\MyDM.exe";
        in.backupDb = "C:\\Users\\u\\AppData\\Local\\MyDM\\backups\\db.bak";
        in.healthDb = "C:\\Users\\u\\AppData\\Local\\MyDM\\health.sqlite3";
        in.targetDb = "C:\\Users\\u\\AppData\\Local\\MyDM\\downloads.sqlite3";
        in.sha256 = std::string(64, 'a');
        in.version = "1.1.0";
        in.cwd = L"C:\\Users\\u\\AppData\\Local\\MyDM\\updater";
        in.restart = true;
        auto ok = update_handoff::build(in, false);
        auto refused = update_handoff::build(in, true);
        std::printf("cwd=%s\n", wide8(ok.cwd).c_str());
        for (const auto& arg : ok.args) std::printf("arg=%s\n", arg.c_str());
        std::printf("refused=%s\n", refused.ok ? "no" : wide8(refused.failure).c_str());
        return ok.ok && !refused.ok ? 0 : 1;
    }
#endif
    std::vector<std::string> tokens;
    for (int i = 1; i < argc; ++i) tokens.push_back(wide8(argv[i]));
    std::vector<std::string> core;
    WrapperArgs wrap = strip_wrapper_flags(tokens, core);
    if (!wrap.ok) {
        note("usage", "bad wrapper flag (--sha256/--payload/--target-db/"
                      "--wait-timeout-ms/--health-timeout-ms)");
        return kUsage;
    }
    zip_extract::DetachedArgs args = zip_extract::parse_detached_argv(core);
    if (!args.ok) {
        note("usage", std::string("parse_detached_argv: ") +
                          zip_extract::to_string(args.reason) + " flag=" +
                          args.failed_flag);
        return kUsage;
    }
    std::wstring staged = utf8w(args.staged_path);
    std::wstring target = utf8w(args.target_exe);
    std::wstring backup_exe = utf8w(args.backup_exe);
    std::wstring backup_db = utf8w(args.backup_db);
    std::wstring health_db = utf8w(args.health_db);
    std::wstring target_db = utf8w(wrap.target_db);
    std::string payload = !wrap.payload.empty()
        ? wrap.payload : basename_of_any(args.target_exe);

    if (!wrap.full_package.empty()) {
        full_package_update::Request request;
        request.install = std::filesystem::path(target).parent_path();
        request.target = target;
        request.staged = staged;
        request.backupExe = backup_exe;
        request.backupDb = backup_db;
        request.healthDb = health_db;
        request.database = target_db;
        request.expectedVersion = utf8w(wrap.full_package);
        request.expectedSha256 = utf8w(wrap.sha256);
        request.restart = wrap.restart;
        request.pid = args.pid;
        request.waitTimeoutMs = wrap.wait_timeout_ms;
        request.healthTimeoutMs = wrap.health_timeout_ms;
        request.hash = [](HANDLE file, std::string& out) {
            return sha256_handle_w(file, out);
        };
        request.health = [](const std::filesystem::path& exe,
                            const std::filesystem::path& db,
                            DWORD timeout, DWORD& code) {
            return run_health_self_test(exe.wstring(), db.wstring(), timeout, code);
        };
        std::string detail;
        int code = full_package_update::run(request, detail);
        if (code) note("full_package", detail);
        else std::fprintf(stderr, "mydm-detached: ok full-package target=%s\n",
                          args.target_exe.c_str());
        return code;
    }

    // The plan builder needs the parent-backups fact; measure it now so
    // a missing backup gets its own exit class instead of a generic
    // plan refusal. (The require_parent_backups step re-checks later.)
    bool backups_present = file_present_nonempty(backup_exe) &&
                           file_present_nonempty(backup_db);

    zip_extract::DetachedPlanInput plan_in;
    plan_in.args = args;
    plan_in.expected_staged_sha256 = wrap.sha256;
    plan_in.payload_exe_basename = payload;
    plan_in.backups_already_done_by_parent = backups_present;
    zip_extract::DetachedPlan plan = zip_extract::build_detached_plan(plan_in);
    if (!plan.allowed) {
        if (plan.reason == zip_extract::DetachedReject::backups_not_done) {
            note("backups_missing", args.backup_exe + " / " + args.backup_db);
            return kBackupsMissing;
        }
        note("plan_refused", zip_extract::to_string(plan.reason));
        return kPlanRefused;
    }

    std::wstring payload_path = staged + L".extracted.exe";
    bool renamed = false;
    int failure = kOk;
    std::string failure_detail;

    auto rollback = [&]() -> bool {
        bool ok = copy_overwrite_w(backup_exe, target);
        if (!target_db.empty()) {
            ok = copy_overwrite_w(backup_db, target_db) && ok;
        } else {
            note("rollback_db_skipped",
                 "no --target-db given; exe restored only");
        }
        DeleteFileW(payload_path.c_str());
        return ok;
    };

    // Execute plan steps in order; rollback_on_failure is dispatched
    // only from the rename/health failure paths below.
    for (const zip_extract::DetachedStep& step : plan.steps) {
        if (step.rollback_only) continue;
        std::fprintf(stderr, "mydm-detached: step %s %s\n",
                     zip_extract::to_string(step.kind), step.target.c_str());
        switch (step.kind) {
            case zip_extract::DetachedStepKind::wait_for_pid_exit: {
                if (!wait_for_pid_exit_ms(args.pid, wrap.wait_timeout_ms)) {
                    failure = kPidWait;
                    failure_detail = "pid=" + std::to_string(args.pid);
                }
                break;
            }
            case zip_extract::DetachedStepKind::verify_staged_hash: {
                std::string measured;
                if (!sha256_file_w(staged, measured) ||
                    measured != plan.expected_staged_sha256) {
                    failure = kStagedHash;
                    failure_detail = "measured=" + measured +
                                     " expected=" + plan.expected_staged_sha256;
                }
                break;
            }
            case zip_extract::DetachedStepKind::require_parent_backups: {
                if (!file_present_nonempty(backup_exe) ||
                    !file_present_nonempty(backup_db)) {
                    failure = kBackupsMissing;
                    failure_detail = args.backup_exe + " / " + args.backup_db;
                }
                break;
            }
            case zip_extract::DetachedStepKind::extract_payload_exe: {
                zip_extract::ZipLimits limits; // explicit defaults
                zip_extract::ExtractOptions opts;
                opts.limits = limits;
                opts.use_default_decompress = true; // native inflate
                zip_extract::ZipEntry selected;
                zip_extract::ExtractResult er =
                    zip_extract::extract_payload_to_file(
                        staged, plan.payload_exe_basename, payload_path,
                        opts, selected);
                if (!er.ok) {
                    DeleteFileW(payload_path.c_str());
                    failure = kExtract;
                    failure_detail = std::string(zip_extract::to_string(er.reason)) +
                                     " entry=" + er.entry;
                }
                break;
            }
            case zip_extract::DetachedStepKind::rename_into_place: {
                if (!MoveFileExW(payload_path.c_str(), target.c_str(),
                                 MOVEFILE_REPLACE_EXISTING |
                                     MOVEFILE_COPY_ALLOWED)) {
                    failure = kRename;
                    failure_detail = "win32=" + std::to_string(GetLastError());
                } else {
                    renamed = true;
                }
                break;
            }
            case zip_extract::DetachedStepKind::health_self_test: {
                DWORD code = 0;
                if (!run_health_self_test(target, health_db,
                                          wrap.health_timeout_ms, code)) {
                    failure = kHealth;
                    failure_detail = "exit=" + std::to_string(code);
                }
                break;
            }
            case zip_extract::DetachedStepKind::rollback_on_failure:
                break; // handled below, never on the happy path
        }
        if (failure != kOk) break;
    }

    if (failure == kOk && renamed) {
        std::fprintf(stderr, "mydm-detached: ok target=%s\n",
                     args.target_exe.c_str());
        return kOk;
    }
    if (failure == kOk) { // plan ended without rename (defensive)
        note("io", "plan finished without rename");
        return kIo;
    }
    note("failed", "code=" + std::to_string(failure) + " " + failure_detail);
    if (failure == kRename || failure == kHealth) {
        // rollback_on_failure step: restore exe (+ db when known).
        if (!rollback()) {
            note("rollback_failed", failure_detail);
            return kRollbackFailed;
        }
        note("rolled_back", failure_detail);
    }
    return failure;
}
