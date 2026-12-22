#pragma once
// Completion actions for the per-download progress window: what MyDM should
// do once a download finishes.
//
// Safety rule: an action fires only when the owning download finishes AND no
// other download is still active (downloading/queued). The caller re-checks
// that count after a short timer delay, so a new download starting in between
// cancels the action. Exit goes through the real application exit path, never
// a tray-hiding WM_CLOSE. "Force" is destructive and opt-in: it terminates
// processes / skips the shutdown prompt, so it is only passed through when the
// user explicitly checked it.
//
// Pure helpers (power_action_name / power_action_from_name / any_action /
// describe_action) carry no Win32 dependency and are exercised by the compile
// harness; the thin wrappers below are the only OS calls.

#include <windows.h>
#include <shellapi.h>
#include <string>

namespace completion_actions {

enum class PowerAction { none, shutdown, sleep, hibernate };

struct CompletionOptions {
    bool show_dialog = false;
    bool exit_app = false;
    PowerAction power = PowerAction::none;
    bool force = false;
    std::wstring open_file;
};

inline const wchar_t* power_action_name(PowerAction action) {
    switch (action) {
        case PowerAction::shutdown: return L"shutdown";
        case PowerAction::sleep: return L"sleep";
        case PowerAction::hibernate: return L"hibernate";
        default: return L"";
    }
}

inline PowerAction power_action_from_name(const std::wstring& name) {
    if (name == L"shutdown") return PowerAction::shutdown;
    if (name == L"sleep") return PowerAction::sleep;
    if (name == L"hibernate") return PowerAction::hibernate;
    return PowerAction::none;
}

inline bool any_action(const CompletionOptions& options) {
    return options.exit_app || options.power != PowerAction::none ||
           !options.open_file.empty();
}

// Human-readable confirmation line (balloon/log). The strongest action wins
// when several are configured: power > exit > open.
inline std::wstring describe_action(const CompletionOptions& options) {
    switch (options.power) {
        case PowerAction::shutdown:
            return L"Shutting down when downloads finish";
        case PowerAction::sleep:
            return L"Sleeping when downloads finish";
        case PowerAction::hibernate:
            return L"Hibernating when downloads finish";
        default:
            break;
    }
    if (options.exit_app) return L"Exiting MyDM when downloads finish";
    if (!options.open_file.empty())
        return L"Opening " + options.open_file +
               L" when this download finishes";
    return L"";
}

// --- Win32 wrappers ---------------------------------------------------------

inline bool acquire_shutdown_privilege() {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(),
                          TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, &token))
        return false;
    LUID luid{};
    bool ok = LookupPrivilegeValueW(nullptr, L"SeShutdownPrivilege",
                                   &luid) != FALSE;
    if (ok) {
        TOKEN_PRIVILEGES privileges{};
        privileges.PrivilegeCount = 1;
        privileges.Privileges[0].Luid = luid;
        privileges.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED;
        ok = AdjustTokenPrivileges(token, FALSE, &privileges, 0, nullptr,
                                  nullptr) != FALSE &&
             GetLastError() == ERROR_SUCCESS;
    }
    CloseHandle(token);
    return ok;
}

// powrprof entry points are resolved dynamically so odd SKUs without the
// library/API still link and simply report "not available".
inline FARPROC power_proc(const char* name) {
    static HMODULE module = LoadLibraryW(L"powrprof.dll");
    return module ? GetProcAddress(module, name) : nullptr;
}

inline bool suspend_available() {
    using Fn = BOOLEAN(WINAPI*)();
    auto fn = reinterpret_cast<Fn>(power_proc("IsPwrSuspendAllowed"));
    return fn && fn() != FALSE;
}

inline bool hibernate_available() {
    using Fn = BOOLEAN(WINAPI*)();
    auto fn = reinterpret_cast<Fn>(power_proc("IsPwrHibernateAllowed"));
    return fn && fn() != FALSE;
}

inline bool perform_power_action(PowerAction action, bool force) {
    if (action == PowerAction::none) return false;
    acquire_shutdown_privilege();
    if (action == PowerAction::shutdown) {
        wchar_t message[] = L"MyDM: downloads finished.";
        DWORD flags = EWX_SHUTDOWN | EWX_POWEROFF;
        if (force) flags |= EWX_FORCE;
        return InitiateSystemShutdownExW(nullptr, message, force ? 0 : 10,
                                         FALSE, flags, 0) != FALSE;
    }
    // SetSuspendState is powrprof too: resolve it dynamically like the
    // availability probes so no extra import library is required.
    using Fn = BOOLEAN(WINAPI*)(BOOLEAN, BOOLEAN, BOOLEAN);
    auto fn = reinterpret_cast<Fn>(power_proc("SetSuspendState"));
    if (!fn) return false;
    const BOOLEAN hibernate = action == PowerAction::hibernate ? TRUE : FALSE;
    return fn(hibernate, FALSE, force ? TRUE : FALSE) != FALSE;
}

inline bool open_file_after_completion(const std::wstring& path) {
    if (path.empty()) return false;
    return reinterpret_cast<INT_PTR>(ShellExecuteW(
               nullptr, L"open", path.c_str(), nullptr, nullptr,
               SW_SHOWNORMAL)) > 32;
}

} // namespace completion_actions
