// Lightweight native-messaging host launcher.
//
// Browsers start a native messaging host with stdio pipes connected. This
// launcher accepts the launch shapes browsers actually use, then starts the
// adjacent MyDM.exe in its existing `--native-host` mode (framed stdio) with
// the SAME standard handles inherited, waits for it, and propagates its exit
// status. It contains no download engine and no Python fallback.
//
// Accepted launch shapes (case-insensitive where noted):
//   (no arguments)                          Firefox legacy / direct start
//   --native-host                           explicit host mode
//   chrome-extension://<id>[/] [HWND]        Chromium
//   chrome-extension://<id>[/] --parent-window=<HWND>
//   moz-extension://<id>[/] [...]           Firefox WebExtension origin
//   <path-to-manifest>.json [<extension-id>] Firefox manifest shape
// Anything else is rejected with exit code 2 without starting the engine.
//
// Exit codes: 0..255 propagate the child's exit code; 2 bad launch shape;
// 127 adjacent MyDM.exe missing or could not be started.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <string>

namespace {

bool starts_with_ci(const std::wstring& value, const wchar_t* prefix) {
    const size_t n = wcslen(prefix);
    return value.size() >= n && _wcsnicmp(value.c_str(), prefix, n) == 0;
}

bool ends_with_ci(const std::wstring& value, const wchar_t* suffix) {
    const size_t n = wcslen(suffix);
    return value.size() >= n &&
           _wcsnicmp(value.c_str() + value.size() - n, suffix, n) == 0;
}

// A parent-window token is either a decimal handle or --parent-window=<handle>.
bool parent_window_arg(const std::wstring& arg) {
    constexpr auto prefix = L"--parent-window=";
    const size_t offset = starts_with_ci(arg, prefix) ? wcslen(prefix) : 0;
    return arg.size() > offset && arg.find_first_not_of(L"0123456789", offset) == std::wstring::npos;
}

bool is_origin_arg(const std::wstring& arg) {
    return starts_with_ci(arg, L"chrome-extension://") ||
           starts_with_ci(arg, L"moz-extension://");
}

bool known_launch_shape(int argc, wchar_t** argv) {
    if (argc <= 1) return true;
    const std::wstring first = argv[1];
    if (_wcsicmp(first.c_str(), L"--native-host") == 0) return argc == 2;
    if (is_origin_arg(first)) {
        // Chromium passes the origin plus the browser window handle; recent
        // versions may spell it --parent-window=<handle>.
        return argc == 2 || (argc == 3 && parent_window_arg(argv[2]));
    }
    if (ends_with_ci(first, L".json")) {
        // Firefox passes the manifest path and (Firefox 55+) the extension
        // id. At most one trailing id token is expected.
        return argc <= 3;
    }
    return false;
}

void write_stderr(const std::wstring& text) {
    HANDLE error = GetStdHandle(STD_ERROR_HANDLE);
    if (error == nullptr || error == INVALID_HANDLE_VALUE) return;
    std::string utf8(text.size() * 4, '\0');
    int size = WideCharToMultiByte(CP_UTF8, 0, text.data(), int(text.size()),
                                   utf8.data(), int(utf8.size()), nullptr, nullptr);
    DWORD written = 0;
    if (size) WriteFile(error, utf8.data(), DWORD(size), &written, nullptr);
}

std::wstring module_path() {
    std::wstring buffer(32768, L'\0');
    DWORD length = GetModuleFileNameW(nullptr, buffer.data(),
                                     DWORD(buffer.size()));
    buffer.resize(length);
    return buffer;
}

std::wstring directory_of(const std::wstring& path) {
    size_t slash = path.find_last_of(L"\\/");
    return slash == std::wstring::npos ? std::wstring() : path.substr(0, slash);
}

std::wstring quote(const std::wstring& value) {
    // Paths here are local absolute paths; still quote them for the child.
    return L"\"" + value + L"\"";
}

// Duplicate a standard handle as inheritable so STARTF_USESTDHANDLES works
// even when the browser (or a test harness) created non-inheritable handles.
HANDLE inheritable(HANDLE handle, bool& duplicated) {
    duplicated = false;
    if (handle == nullptr || handle == INVALID_HANDLE_VALUE) return handle;
    HANDLE copy = nullptr;
    if (DuplicateHandle(GetCurrentProcess(), handle, GetCurrentProcess(),
                        &copy, 0, TRUE, DUPLICATE_SAME_ACCESS)) {
        duplicated = true;
        return copy;
    }
    return handle;
}

} // namespace

int wmain(int argc, wchar_t** argv) {
    if (!known_launch_shape(argc, argv)) {
        write_stderr(
            L"MyDMHost: unrecognized launch arguments. Expected no arguments, "
            L"--native-host, a Chromium origin with an optional parent window, "
            L"or a Firefox manifest path with an optional extension id.\n");
        return 2;
    }

    const std::wstring self = module_path();
    const std::wstring dir = directory_of(self);
    if (dir.empty()) {
        write_stderr(L"MyDMHost: cannot determine the launcher directory.\n");
        return 127;
    }
    const std::wstring engine = dir + L"\\MyDM.exe";
    if (GetFileAttributesW(engine.c_str()) == INVALID_FILE_ATTRIBUTES) {
        write_stderr(L"MyDMHost: adjacent engine not found: " + engine + L"\n");
        return 127;
    }

    bool dup_in = false, dup_out = false, dup_err = false;
    HANDLE in = inheritable(GetStdHandle(STD_INPUT_HANDLE), dup_in);
    HANDLE out = inheritable(GetStdHandle(STD_OUTPUT_HANDLE), dup_out);
    HANDLE err = inheritable(GetStdHandle(STD_ERROR_HANDLE), dup_err);

    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = in;
    startup.hStdOutput = out;
    startup.hStdError = err;
    PROCESS_INFORMATION process{};

    std::wstring command = quote(engine) + L" --native-host";
    std::wstring mutable_command = command; // CreateProcessW may write to it
    BOOL started = CreateProcessW(engine.c_str(), mutable_command.data(),
                                  nullptr, nullptr, TRUE, 0, nullptr, dir.c_str(),
                                  &startup, &process);
    if (dup_in) CloseHandle(in);
    if (dup_out) CloseHandle(out);
    if (dup_err) CloseHandle(err);

    if (!started) {
        write_stderr(L"MyDMHost: could not start " + engine + L" (error " +
                     std::to_wstring(GetLastError()) + L").\n");
        return 127;
    }
    CloseHandle(process.hThread);
    WaitForSingleObject(process.hProcess, INFINITE);
    DWORD exit_code = 0;
    if (!GetExitCodeProcess(process.hProcess, &exit_code)) {
        CloseHandle(process.hProcess);
        return 127;
    }
    CloseHandle(process.hProcess);
    return static_cast<int>(exit_code);
}
