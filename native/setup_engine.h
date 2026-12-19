#pragma once
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shlobj.h>
#include <shellapi.h>
#include <commctrl.h>
#include <tlhelp32.h>
#include <winver.h>
#include <filesystem>
#include <fstream>
#include <functional>
#include <array>
#include <cstdint>
#include <vector>
#include <stdexcept>
#include "json.h"
#include "managed_files.h"
#include "install_identity.h"
#include <cstring>
#include "zip_extract.h"

namespace setup {
namespace fs = std::filesystem;
using Path = fs::path;
using Text = std::wstring;
using zip_extract::wide_to_utf8_of;
using zip_extract::utf8_to_wide_lenient;
using Progress = std::function<void(int, const Text&)>;
constexpr auto host = L"com.mydm.host";
constexpr auto marker = L"mydm-install.json";
constexpr auto app = L"MyDM.exe";
constexpr auto uninstall = L"MyDMUninstall.exe";
constexpr auto updater = L"MyDMUpdater.exe";
constexpr auto launcher = L"MyDMHost.exe";
constexpr auto label = L"MyDM Beta";
constexpr auto defaultId = L"nihibmlkjbinhokgdnchoennmdihbije";
constexpr auto firefoxId = L"mydm@example.com";
constexpr auto appsKey = L"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\MyDMBeta";
constexpr auto runKey = L"Software\\Microsoft\\Windows\\CurrentVersion\\Run";

inline void require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}
inline Text env(const wchar_t* name) {
    wchar_t buf[32768]{};
    DWORD n = GetEnvironmentVariableW(name, buf, std::size(buf));
    return n && n < std::size(buf) ? buf : L"";
}
inline Path module() {
    wchar_t buf[32768]{};
    GetModuleFileNameW(nullptr, buf, std::size(buf));
    return buf;
}
inline bool same(const Path& a, const Path& b) {
    return !_wcsicmp(a.lexically_normal().c_str(), b.lexically_normal().c_str());
}
inline bool under(const Path& child, const Path& parent) {
    if (!child.is_absolute() || !parent.is_absolute()) return false;
    Text c = child.lexically_normal().wstring();
    Text p = parent.lexically_normal().wstring();
    while (!p.empty() && (p.back() == L'\\' || p.back() == L'/')) p.pop_back();
    if (c.size() < p.size() || _wcsnicmp(c.c_str(), p.c_str(), p.size())) return false;
    return c.size() == p.size() || c[p.size()] == L'\\' || c[p.size()] == L'/';
}
inline Text unique() {
    GUID id{};
    wchar_t buf[40]{};
    require(SUCCEEDED(CoCreateGuid(&id)) && StringFromGUID2(id, buf, 40), "Cannot create staging ID.");
    return buf;
}
inline Json readJson(const Path& path) {
    if (!fs::is_regular_file(path) || fs::file_size(path) > 65536) return {};
    std::ifstream in(path, std::ios::binary);
    std::string data(std::istreambuf_iterator<char>(in), {});
    Json obj;
    return JsonParser(data).parse(obj) ? obj : Json{};
}
inline void writeBytes(const Path& path, const char* data, size_t size) {
    std::ofstream out(path, std::ios::binary);
    out.write(data, std::streamsize(size));
    out.close();
    require(out.good(), "Cannot write a setup file. Check free space and folder permissions.");
}
inline void checkPath(Path p) {
    require(p.is_absolute() && p.root_name().native().size() == 2,
            "Choose an absolute folder on a local drive.");
    const Path original = p;
    for (; p.has_relative_path(); p = p.parent_path()) {
        const Text leaf = p.filename().native();
        require(!leaf.empty() && leaf.back() != L'.' && leaf.back() != L' ' &&
                leaf.find_first_of(L"<>:\"|?*") == Text::npos, "Invalid setup path.");
        DWORD attr = GetFileAttributesW(p.c_str());
        require(attr == INVALID_FILE_ATTRIBUTES || !(attr & FILE_ATTRIBUTE_REPARSE_POINT),
                "Setup cannot use a linked folder or file.");
    }
#ifdef MYDM_SETUP_TEST_BUILD
    Path root = env(L"MYDM_SETUP_TEST_ROOT");
    require(root.is_absolute() && under(original, root),
            "Test setup path escapes its disposable sandbox.");
#endif
}
inline Path destination(const Text& raw) {
    Path p = Path(raw).lexically_normal();
    if (p.has_relative_path() && !p.has_filename()) p = p.parent_path();
    checkPath(p);
    require(p.has_relative_path() && !same(p, module().parent_path()),
            "Choose a dedicated installation folder.");
    return p;
}
inline std::array<int, 3> versionParts(const Text& v) {
    std::array<int, 3> result{};
    int pos = 0, digits = 0;
    for (auto c : v) {
        if (c == L'.' && pos < 2 && digits) { ++pos; digits = 0; }
        else if (c >= L'0' && c <= L'9' && ++digits <= 9)
            result[pos] = result[pos] * 10 + c - L'0';
        else return {};
    }
    return pos == 2 && digits ? result : std::array<int,3>{};
}
// Older Python installs predate mydm-install.json: read ProductVersion.
inline Text legacyExeVersion(const Path& exe) {
    DWORD size = GetFileVersionInfoSizeW(exe.c_str(), nullptr);
    if (!size) return {};
    std::vector<char> data(size);
    if (!GetFileVersionInfoW(exe.c_str(), 0, size, data.data())) return {};
    void* value = nullptr;
    UINT length = 0;
    if (!VerQueryValueW(data.data(), L"\\StringFileInfo\\040904b0\\ProductVersion",
                        &value, &length) || !value || !length)
        return {};
    Text version(static_cast<const wchar_t*>(value), length);
    while (!version.empty() && version.back() == L'\0') version.pop_back();
    return versionParts(version) != std::array<int,3>{} ? version : Text{};
}
inline Text legacyProductName(const Path& exe) {
    DWORD size = GetFileVersionInfoSizeW(exe.c_str(), nullptr);
    if (!size) return {};
    std::vector<char> data(size);
    if (!GetFileVersionInfoW(exe.c_str(), 0, size, data.data())) return {};
    void* value = nullptr;
    UINT length = 0;
    if (!VerQueryValueW(data.data(), L"\\StringFileInfo\\040904b0\\ProductName",
                        &value, &length) || !value || !length)
        return {};
    Text name(static_cast<const wchar_t*>(value), length);
    while (!name.empty() && name.back() == L'\0') name.pop_back();
    return name;
}
inline Text legacyMyDMVersion(const Path& exe) {
    return legacyProductName(exe) == L"MyDM" ? legacyExeVersion(exe) : Text{};
}
inline Text installedVersion(const Path& dir) {
    auto identity = install_identity::read(dir / app);
    return identity.valid ? identity.version : Text{};
}
// Loose markers are only evidence for Python/older native upgrades.
inline Text legacyMarkerVersion(const Path& dir) {
    Json record = readJson(dir / marker);
    if (record.string("product") != "MyDM") return {};
    auto version = utf8_to_wide_lenient(record.string("version"));
    return version.empty() ? Text{} : version;
}
inline bool sameContents(const Path& a, const Path& b) {
    std::error_code ec;
    if (fs::file_size(a, ec) != fs::file_size(b, ec)) return false;
    std::ifstream x(a, std::ios::binary), y(b, std::ios::binary);
    if (!x || !y) return false;
    std::array<char, 65536> xb{}, yb{};
    while (x) {
        x.read(xb.data(), xb.size());
        y.read(yb.data(), yb.size());
        if (x.gcount() != y.gcount() ||
                std::memcmp(xb.data(), yb.data(), size_t(x.gcount()))) return false;
    }
    return true;
}
// Python install_record.inspect: marker first, then legacy VERSIONINFO.
inline Text inspectVersion(const Path& dir) {
    if (!fs::is_regular_file(dir / app)) return {};
    Text version = installedVersion(dir);
    if (!version.empty()) return version;
    version = legacyExeVersion(dir / app);
    return version.empty() ? L"unknown" : version;
}
inline bool peIdentity(const Path& exe) {
    std::ifstream in(exe, std::ios::binary);
    if (!in) return false;
    unsigned char dos[64]{};
    in.read(reinterpret_cast<char*>(dos), sizeof(dos));
    if (in.gcount() < 64 || dos[0] != 'M' || dos[1] != 'Z') return false;
    DWORD offset = DWORD(dos[0x3C]) | (DWORD(dos[0x3D]) << 8) |
                   (DWORD(dos[0x3E]) << 16) | (DWORD(dos[0x3F]) << 24);
    if (!offset) return false;
    in.seekg(offset);
    char signature[4]{};
    in.read(signature, 4);
    return in.gcount() == 4 && signature[0] == 'P' && signature[1] == 'E' &&
           signature[2] == 0 && signature[3] == 0;
}
inline bool recognizedBinary(const Path& dir) {
    for (auto name : {launcher, uninstall, updater, L"MyDMUpdater.exe"})
        if (fs::is_regular_file(dir / name)) return true;
    return false;
}
inline bool ownedProcessPath(const Path& executable, const Path& installDir) {
    if (!same(executable.parent_path(), installDir)) return false;
    return !_wcsicmp(executable.filename().c_str(), app) ||
           !_wcsicmp(executable.filename().c_str(), launcher);
}
inline void stopProcesses(const Path& dir) {
#ifdef MYDM_SETUP_TEST_BUILD
    (void)dir; // Tests match paths only and never terminate real processes.
#else
    HANDLE snapshot = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snapshot == INVALID_HANDLE_VALUE) return;
    PROCESSENTRY32W entry{sizeof(entry)};
    for (BOOL ok = Process32FirstW(snapshot, &entry); ok; ok = Process32NextW(snapshot, &entry)) {
        if (_wcsicmp(entry.szExeFile, app) && _wcsicmp(entry.szExeFile, launcher)) continue;
        HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE | SYNCHRONIZE,
                                     FALSE, entry.th32ProcessID);
        if (!process) continue;
        wchar_t path[32768]{};
        DWORD size = DWORD(std::size(path));
        bool owned = QueryFullProcessImageNameW(process, 0, path, &size) &&
                     ownedProcessPath(path, dir);
        if (owned) {
            TerminateProcess(process, 1);
            WaitForSingleObject(process, 5000);
        }
        CloseHandle(process);
    }
    CloseHandle(snapshot);
#endif
}

struct Options {
    Text dir, version, extensionId = defaultId;
    bool shortcut = true, menu = true, registerHost = true, startup = false;
    bool launch = true, replace = false, full = false, silent = false;
};

inline Text regRead(HKEY root, const Text& key, const Text& name) {
    wchar_t value[4096]{};
    DWORD bytes = sizeof(value);
    return RegGetValueW(root, key.c_str(), name.c_str(), RRF_RT_REG_SZ,
                        nullptr, value, &bytes) == ERROR_SUCCESS ? value : L"";
}
inline bool regReadDword(HKEY root, const Text& key, const Text& name, DWORD& value) {
    DWORD bytes = sizeof(value);
    return RegGetValueW(root, key.c_str(), name.c_str(), RRF_RT_REG_DWORD,
                        nullptr, &value, &bytes) == ERROR_SUCCESS;
}
inline void regWrite(HKEY root, const Text& key, const Text& name, const Text& value) {
    if (value.empty()) {
        LONG rc = RegDeleteKeyValueW(root, key.c_str(), name.c_str());
        require(rc == ERROR_SUCCESS || rc == ERROR_FILE_NOT_FOUND, "Cannot clear a registry value.");
    } else {
        require(RegSetKeyValueW(root, key.c_str(), name.c_str(), REG_SZ,
                value.c_str(), DWORD((value.size()+1)*sizeof(wchar_t))) == ERROR_SUCCESS,
                "Cannot register MyDM for this user.");
    }
}
inline void regWriteDword(HKEY root, const Text& key, const Text& name, DWORD value) {
    require(RegSetKeyValueW(root, key.c_str(), name.c_str(), REG_DWORD,
            &value, sizeof(value)) == ERROR_SUCCESS, "Cannot register MyDM for this user.");
}

struct HostKey { HKEY root; Text key; };
struct Layout {
#ifdef MYDM_SETUP_TEST_BUILD
    HKEY machine = HKEY_CURRENT_USER, user = HKEY_CURRENT_USER;
#else
    HKEY machine = HKEY_LOCAL_MACHINE, user = HKEY_CURRENT_USER;
#endif
    Text machinePrefix, userPrefix, apps, run;
    std::vector<HostKey> hosts;
    Path root, local, roaming, profile, programFiles, programData;
    Path updaterDir, uninstallerDir, backupDir, desktop, menu, manifest, db;
    Layout() {
#ifdef MYDM_SETUP_TEST_BUILD
        Text test = env(L"MYDM_SETUP_TEST_ID");
        require(test.size() == 32 && test.find_first_not_of(L"0123456789abcdef") == Text::npos,
                "Invalid test namespace.");
        root = env(L"MYDM_SETUP_TEST_ROOT");
        require(root.is_absolute() && fs::is_directory(root),
                "The test setup requires an existing MYDM_SETUP_TEST_ROOT.");
        std::string sentinel;
        {
            std::ifstream in(root / L".mydm-sandbox", std::ios::binary);
            sentinel.assign(std::istreambuf_iterator<char>(in), {});
        }
        require(sentinel == wide_to_utf8_of(test),
                "The test sandbox sentinel does not match MYDM_SETUP_TEST_ID.");
        machinePrefix = L"Software\\MyDMSetupTests\\" + test + L"\\HKLM\\";
        userPrefix = L"Software\\MyDMSetupTests\\" + test + L"\\HKCU\\";
        local = root / L"Local";
        roaming = root / L"Roaming";
        profile = root / L"User";
        programFiles = root / L"ProgramFiles";
        programData = root / L"ProgramData";
#else
        local = env(L"LOCALAPPDATA");
        roaming = env(L"APPDATA");
        profile = env(L"USERPROFILE");
        programFiles = env(L"ProgramFiles");
        if (programFiles.empty()) programFiles = L"C:\\Program Files";
        programData = env(L"ProgramData");
        if (programData.empty()) programData = L"C:\\ProgramData";
#endif
        require(local.is_absolute() && roaming.is_absolute() && profile.is_absolute(),
                "The Windows user profile is unavailable.");
        apps = machinePrefix + appsKey;
        run = userPrefix + runKey;
        for (Text vendor : {L"Google\\Chrome", L"Microsoft\\Edge", L"Mozilla"})
            hosts.push_back({user, userPrefix + L"Software\\" + vendor +
                             L"\\NativeMessagingHosts\\" + host});
        updaterDir = local / L"MyDM" / L"updater";
        uninstallerDir = local / L"MyDM" / L"uninstaller";
        backupDir = local / L"MyDM" / L"backups";
        db = local / L"MyDM" / L"native-preview.sqlite3";
        manifest = roaming / L"MyDM" / (Text(host) + L".json");
        desktop = profile / L"Desktop";
        menu = programData / L"Microsoft" / L"Windows" / L"Start Menu" / L"Programs" / L"MyDM";
#ifndef MYDM_SETUP_TEST_BUILD
        wchar_t path[MAX_PATH];
        if (SUCCEEDED(SHGetFolderPathW(nullptr, CSIDL_DESKTOPDIRECTORY, nullptr, 0, path)))
            desktop = path;
        if (SUCCEEDED(SHGetFolderPathW(nullptr, CSIDL_COMMON_PROGRAMS, nullptr, 0, path)))
            menu = Path(path) / L"MyDM";
#endif
    }
    Path defaultDir() const { return programFiles / L"MyDM"; }
    Path registered() const {
        Text path = regRead(machine, apps, L"InstallLocation");
        if (path.empty()) return {};
        Path dir = Path(path);
        return inspectVersion(dir).empty() ? Path{} : dir;
    }
    Text registeredVersion(const Path& dir) const {
        return same(Path(regRead(machine, apps, L"InstallLocation")), dir)
            ? regRead(machine, apps, L"DisplayVersion") : Text{};
    }
    // One version source for the GUI, install and overwrite decisions.
    Text effectiveVersion(const Path& dir) const {
        if (!fs::is_regular_file(dir / app)) return {};
        Text version = installedVersion(dir);
        if (version.empty()) version = legacyMarkerVersion(dir);
        if (version.empty()) version = legacyExeVersion(dir / app);
        if (version.empty()) version = registeredVersion(dir);
        return version.empty() ? L"unknown" : version;
    }
};

// All entries in this list are relative to the install folder. In particular,
// neither the registry nor the installed marker supplies deletion targets.
inline std::vector<Path> files() { return managed_files::list(); }

struct Scratch {
    Path dir;
    Scratch() {
#ifdef MYDM_SETUP_TEST_BUILD
        Path root = env(L"MYDM_SETUP_TEST_ROOT");
        require(root.is_absolute(), "The test setup requires MYDM_SETUP_TEST_ROOT.");
        dir = root / L"Temp" / (L"MyDM-setup-" + unique());
#else
        dir = fs::temp_directory_path() / (L"MyDM-setup-" + unique());
#endif
        fs::create_directories(dir.parent_path());
        require(fs::create_directory(dir), "Cannot create a private staging folder.");
    }
    ~Scratch() { std::error_code ec; fs::remove_all(dir, ec); }
};

// Restore replaced files and values in reverse order on a partial install.
struct Changes {
    Path backup;
    std::vector<std::function<void()>> undo;
    explicit Changes(Path p):backup(std::move(p)) {}
    ~Changes() {
        for (auto i = undo.rbegin(); i != undo.rend(); ++i)
            try { (*i)(); } catch (...) { /* original backup remains available */ }
    }
    void save(Path path, Path relative) {
        checkPath(path);
        if (fs::exists(path)) {
            Path saved = backup / relative;
            checkPath(saved);
            fs::create_directories(saved.parent_path());
            fs::copy_file(path, saved);
            undo.push_back([=]{ fs::copy_file(saved, path, fs::copy_options::overwrite_existing); });
        } else {
            std::vector<Path> missing;
            for (auto parent = path.parent_path(); parent.has_relative_path() && !fs::exists(parent);
                 parent = parent.parent_path()) missing.push_back(parent);
            for (auto it = missing.rbegin(); it != missing.rend(); ++it) {
                if (fs::create_directory(*it))
                    undo.push_back([dir=*it]{ if (fs::is_directory(dir)) fs::remove(dir); });
            }
            undo.push_back([=]{ fs::remove(path); });
        }
    }
    void value(HKEY root, Text key, Text name, Text data) {
        auto old = regRead(root, key, name);
        if (old == data) return;
        undo.push_back([=]{
            regWrite(root, key, name, old);
            if (old.empty() && name.empty()) RegDeleteKeyW(root, key.c_str());
        });
        regWrite(root, key, name, data);
    }
    void dword(HKEY root, Text key, Text name, DWORD data) {
        DWORD old = 0;
        bool existed = regReadDword(root, key, name, old);
        undo.push_back([=]{
            if (existed) regWriteDword(root, key, name, old);
            else RegDeleteKeyValueW(root, key.c_str(), name.c_str());
        });
        regWriteDword(root, key, name, data);
    }
};

// Copy every file and folder, including unrelated nested data, before an
// install overwrites the tree. Reparse points are refused by checkPath.
inline void backupTree(const Path& source, const Path& backup) {
    if (!fs::exists(source)) return;
    checkPath(source);
    checkPath(backup);
    require(!under(backup, source) && !under(source, backup),
            "Backup and installation folders cannot contain each other.");
    for (auto it = fs::recursive_directory_iterator(source, fs::directory_options::none);
         it != fs::recursive_directory_iterator(); ++it) {
        Path entry = it->path();
        checkPath(entry);
        Path target = backup / fs::relative(entry, source);
        checkPath(target);
        if (it->is_directory()) {
            fs::create_directories(target);
        } else if (it->is_regular_file()) {
            fs::create_directories(target.parent_path());
            fs::copy_file(entry, target, fs::copy_options::overwrite_existing);
        } else {
            throw std::runtime_error("Unexpected entry in the installation folder.");
        }
    }
}
inline void copyFileBytes(const Path& source, const Path& target, unsigned long long& done,
                          unsigned long long total, const Progress& progress, const Text& name) {
    std::ifstream in(source, std::ios::binary);
    std::ofstream out(target, std::ios::binary | std::ios::trunc);
    require(in.good() && out.good(), "Cannot copy the installation files.");
    std::array<char, 262144> buffer{};
    int last = -1;
    while (in) {
        in.read(buffer.data(), std::streamsize(buffer.size()));
        std::streamsize count = in.gcount();
        if (count <= 0) break;
        out.write(buffer.data(), count);
        done += static_cast<unsigned long long>(count);
        int percent = total ? int(30 + 46 * done / total) : 76;
        if (percent != last) {
            last = percent;
            progress(percent, L"Copying " + name);
        }
    }
    out.close();
    require(out.good(), "Cannot copy the installation files.");
}

inline void makeLink(const Path& file, const Path& target, bool create) {
    IShellLinkW* link = nullptr;
    IPersistFile* persist = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_ShellLink, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_IShellLinkW, reinterpret_cast<void**>(&link));
    if (SUCCEEDED(hr)) hr = link->QueryInterface(IID_IPersistFile, reinterpret_cast<void**>(&persist));
    if (SUCCEEDED(hr) && fs::exists(file)) {
        wchar_t previous[MAX_PATH]{};
        hr = persist->Load(file.c_str(), STGM_READ);
        if (SUCCEEDED(hr)) hr = link->GetPath(previous, MAX_PATH, nullptr, SLGP_RAWPATH);
        if (FAILED(hr) || !same(previous, target)) {
            persist->Release(); link->Release();
            if (create) throw std::runtime_error("A shortcut with this name belongs to another installation.");
            return;
        }
    }
    if (create) {
        if (SUCCEEDED(hr)) hr = link->SetPath(target.c_str());
        if (SUCCEEDED(hr)) hr = link->SetWorkingDirectory(target.parent_path().c_str());
        if (SUCCEEDED(hr)) hr = persist->Save(file.c_str(), TRUE);
    }
    if (persist) persist->Release();
    if (link) link->Release();
    require(SUCCEEDED(hr), "Cannot update a Windows shortcut.");
    if (!create) fs::remove(file);
}

inline Text packagedExtensionId(const Path& dir) {
    auto identity = install_identity::read(dir / app);
    Text id = identity.extensionId;
    return id.size() == 32 && id.find_first_not_of(L"abcdefghijklmnop") == Text::npos ? id : Text{};
}

inline void integration(const Layout& l, const Path& dir, const Options& o, Changes& tx) {
    auto shortcut = [&](Path path, Path target, bool enabled) {
        if (!enabled) return; // Unchecked options skip creation; owned links stay.
        tx.save(path, Path(L"links") / path.parent_path().filename() / path.filename());
        makeLink(path, target, true);
    };
    shortcut(l.desktop / L"MyDM.lnk", dir / app, o.shortcut);
    shortcut(l.menu / L"MyDM.lnk", dir / app, o.menu);
    shortcut(l.menu / L"Uninstall MyDM.lnk", l.uninstallerDir / uninstall, o.menu);
    Text command = L"\"" + (dir / app).wstring() + L"\"";
    if (o.startup) tx.value(l.user, l.run, L"MyDM", command);
    else if (regRead(l.user, l.run, L"MyDM") == command) tx.value(l.user, l.run, L"MyDM", L"");
    if (!o.registerHost) return;
    require(o.extensionId.size() == 32 &&
            o.extensionId.find_first_not_of(L"abcdefghijklmnop") == Text::npos,
            "Invalid Chromium extension ID.");
    auto hostPath = (dir / launcher).wstring();
    auto previous = readJson(l.manifest);
    bool ours = same(utf8_to_wide_lenient(previous.string("path")), hostPath);
    require(!fs::exists(l.manifest) || ours, "A different MyDM host is registered.");
    tx.save(l.manifest, L"host.json");
    std::vector<Text> origins{o.extensionId};
    Text packaged = packagedExtensionId(dir);
    if (!packaged.empty() && packaged != o.extensionId) origins.push_back(packaged);
    std::string data = "{\"name\":\"" + wide_to_utf8_of(host) + "\",\"type\":\"stdio\","
        "\"description\":\"MyDM native messaging host\",\"path\":" +
        json_quote(wide_to_utf8_of(hostPath)) + ",\"allowed_origins\":[";
    for (size_t i = 0; i < origins.size(); ++i)
        data += (i ? "," : "") + std::string("\"chrome-extension://") +
                wide_to_utf8_of(origins[i]) + "/\"";
    data += "],\"allowed_extensions\":[\"" + wide_to_utf8_of(Text(firefoxId)) + "\"]}";
    writeBytes(l.manifest, data.data(), data.size());
    for (const auto& h : l.hosts) {
        Text current = regRead(h.root, h.key, L"");
        require(current.empty() || same(current, l.manifest), "Native host registration conflict.");
        tx.value(h.root, h.key, L"", l.manifest.wstring());
    }
}
inline void removeIntegration(const Layout& l, const Path& dir, Changes& tx) {
    auto link = [&](Path path, Path target) {
        if (!fs::exists(path)) return;
        tx.save(path, Path(L"links") / path.parent_path().filename() / path.filename());
        makeLink(path, target, false);
    };
    link(l.desktop / L"MyDM.lnk", dir / app);
    link(l.menu / L"MyDM.lnk", dir / app);
    link(l.menu / L"Uninstall MyDM.lnk", l.uninstallerDir / uninstall);
    Text command = L"\"" + (dir / app).wstring() + L"\"";
    if (regRead(l.user, l.run, L"MyDM") == command) tx.value(l.user, l.run, L"MyDM", L"");
    auto hostPath = (dir / launcher).wstring();
    auto previous = readJson(l.manifest);
    bool ours = same(utf8_to_wide_lenient(previous.string("path")), hostPath);
    if (!ours) return; // Never remove another installation's host registration.
    tx.save(l.manifest, L"host.json");
    fs::remove(l.manifest);
    for (const auto& h : l.hosts) {
        Text current = regRead(h.root, h.key, L"");
        if (same(current, l.manifest.wstring())) {
            tx.value(h.root, h.key, L"", L"");
            RegDeleteKeyW(h.root, h.key.c_str());
        }
    }
}
inline void verifyTarget(const Layout& l, const Path& dir, bool removing) {
    for (const auto& reserved : {l.local, l.updaterDir, l.uninstallerDir, l.backupDir,
             l.db.parent_path(), l.desktop.parent_path(), l.menu, l.manifest.parent_path(),
             l.profile, l.roaming, l.programFiles, l.programData, l.root}) {
        require(!same(dir, reserved), "Choose a separate program folder, not a profile or data folder.");
        require(!under(reserved, dir), "Choose a dedicated installation folder, not a parent folder.");
    }
    require(!under(dir, l.db.parent_path()) && !under(dir, l.manifest.parent_path()),
            "Choose a separate program folder, not a data folder.");
#ifdef MYDM_SETUP_TEST_BUILD
    require(under(dir, l.root), "Choose a folder inside the disposable test root.");
#endif
    checkPath(dir);
    auto known = l.registered();
    require(known.empty() || same(known, dir), "MyDM Beta is registered in another folder.");
    Text effective = l.effectiveVersion(dir);
    bool appPe = peIdentity(dir / app);
    auto identity = install_identity::read(dir / app);
    bool embedded = install_identity::native(identity);
    bool pythonMarker = !legacyMarkerVersion(dir).empty() && appPe;
    bool hasLegacy = !legacyExeVersion(dir / app).empty();
    bool hostPe = peIdentity(dir / launcher);
    if (removing) {
        require(!known.empty(), "No matching MyDM installation was found.");
        require(appPe && !effective.empty(), "No matching MyDM installation was found.");
        require(embedded, "This is not a matching native MyDM installation.");
    } else if (fs::exists(dir) && !fs::is_empty(dir)) {
        require(appPe, "Choose an empty folder or a recognized MyDM installation.");
        bool hostMatch = same(utf8_to_wide_lenient(readJson(l.manifest).string("path")),
                              (dir / launcher).wstring());
        if (known.empty()) {
            require(((embedded || pythonMarker) && hostPe) ||
                    !legacyMyDMVersion(dir / app).empty(),
                    "Choose an empty folder or a recognized MyDM installation.");
        } else if (!embedded && !pythonMarker) {
            require(!legacyMyDMVersion(dir / app).empty() || hostMatch,
                    "The registered folder does not look like a MyDM installation.");
        }
    }
    for (auto file : files()) checkPath(dir / file);
}
inline void prepareTarget(const Path& dir) {
    stopProcesses(dir);
    for (auto name : {app, launcher, updater, uninstall}) {
        Path path = dir / name;
        if (!fs::exists(path)) continue;
        HANDLE h = CreateFileW(path.c_str(), GENERIC_WRITE | DELETE, 0, nullptr, OPEN_EXISTING, 0, nullptr);
        require(h != INVALID_HANDLE_VALUE, "Close MyDM Beta and its browser host, then retry.");
        CloseHandle(h);
    }
}

inline void install(const Layout& l, const Options& o, Progress progress) {
    Path dir = destination(o.dir);
    progress(2, L"Checking the destination...");
    verifyTarget(l, dir, false);
    if (fs::is_regular_file(dir / app) &&
            !install_identity::native(install_identity::read(dir / app)))
        require(o.replace, "Select Overwrite to upgrade a legacy MyDM installation.");
    auto old = l.effectiveVersion(dir);
    bool existing = fs::is_regular_file(dir / app) || !l.registered().empty();
    require(!existing || o.replace || (versionParts(old) != std::array<int,3>{} &&
            versionParts(old) < versionParts(o.version)),
            "Select Overwrite to replace this installed version.");
    Scratch scratch;
    HRSRC data = FindResourceW(nullptr, MAKEINTRESOURCEW(200), MAKEINTRESOURCEW(10));
    require(data != nullptr, "Missing installation package.");
    auto bytes = static_cast<const char*>(LockResource(LoadResource(nullptr, data)));
    require(bytes != nullptr, "Unable to open the installation package.");
    Path zip = scratch.dir / L"package.zip", staged = scratch.dir / L"payload";
    writeBytes(zip, bytes, SizeofResource(nullptr, data));
    progress(10, L"Extracting and checking the installation package...");
    auto extracted = zip_extract::extract_zip(zip.wstring(), staged.wstring(), {});
    auto names = files();
    auto packaged = install_identity::read(staged / app);
    require(extracted.ok && extracted.files_written == names.size() &&
            install_identity::native(packaged) && packaged.version == o.version &&
            install_identity::validExtensionId(packaged.extensionId),
            "The bundled package is incomplete or invalid.");
    for (auto& name : names) require(fs::is_regular_file(staged / name), "A required file is missing.");
    prepareTarget(dir);
    Path backupRoot = l.backupDir / (L"installer-" + unique());
    if (fs::is_regular_file(dir / app)) {
        progress(24, L"Backing up existing installation...");
        backupTree(dir, backupRoot / L"tree");
    } else {
        progress(24, L"Preparing the destination...");
    }
    Changes tx(backupRoot);
    for (auto& name : names) tx.save(dir / name, Path(L"app") / name);
    unsigned long long total = 0;
    for (auto& name : names) total += fs::file_size(staged / name);
    unsigned long long done = 0;
    for (auto& name : names) {
        fs::create_directories((dir / name).parent_path());
        copyFileBytes(staged / name, dir / name, done, total, progress, name.wstring());
    }
    Path legacyMarker = dir / marker;
    if (fs::is_regular_file(legacyMarker) &&
            readJson(legacyMarker).string("product") == "MyDM") {
        tx.save(legacyMarker, L"legacy-marker.json");
        fs::remove(legacyMarker);
    }
    progress(80, L"Installing the update and uninstall helpers...");
    for (auto name : {updater, uninstall}) {
        Path helper = (name == updater ? l.updaterDir : l.uninstallerDir) / name;
        tx.save(helper, Path(L"tools") / name);
        fs::create_directories(helper.parent_path());
        fs::copy_file(dir / name, helper, fs::copy_options::overwrite_existing);
    }
    progress(90, L"Configuring shortcuts and browser integration...");
    integration(l, dir, o, tx);
    tx.value(l.machine, l.apps, L"DisplayName", label);
    tx.value(l.machine, l.apps, L"DisplayVersion", o.version);
    tx.value(l.machine, l.apps, L"Publisher", L"MyDM");
    tx.value(l.machine, l.apps, L"InstallLocation", dir.wstring());
    tx.value(l.machine, l.apps, L"DisplayIcon", (dir/app).wstring());
    tx.value(l.machine, l.apps, L"UninstallString",
             L"\"" + (l.uninstallerDir/uninstall).wstring() + L"\"");
    tx.dword(l.machine, l.apps, L"NoModify", 1);
    tx.undo.clear();
    progress(100, L"Installation complete.");
}

inline void removeEmpty(const Path& dir) {
    std::error_code ec;
    if (fs::is_directory(dir, ec) && fs::is_empty(dir, ec)) fs::remove(dir, ec);
}
inline void removeInstalled(const Layout& l, const Options& o) {
    Path dir = destination(o.dir);
    verifyTarget(l, dir, true);
    prepareTarget(dir);
    Scratch scratch;
    Changes tx(scratch.dir);
    removeIntegration(l, dir, tx);
    for (auto& name : files()) {
        Path file = dir/name;
        if (!fs::exists(file)) continue;
        tx.save(file, Path(L"app") / name);
        fs::remove(file);
    }
    checkPath(l.updaterDir);
    checkPath(l.uninstallerDir);
    Path legacyUpdater = l.updaterDir / L"MyDMDetachedUpdater.exe";
    if (fs::is_regular_file(legacyUpdater) && fs::is_regular_file(l.updaterDir / updater) &&
            sameContents(legacyUpdater, l.updaterDir / updater)) {
        tx.save(legacyUpdater, Path(L"tools") / legacyUpdater.filename());
        fs::remove(legacyUpdater);
    }
    Path removedMarker = dir / marker;
    if (fs::is_regular_file(removedMarker) &&
            readJson(removedMarker).string("product") == "MyDM") {
        tx.save(removedMarker, L"legacy-marker.json");
        fs::remove(removedMarker);
    }
    if (fs::exists(l.updaterDir / updater)) {
        tx.save(l.updaterDir / updater, Path(L"tools") / updater);
        fs::remove(l.updaterDir / updater);
    }
    const Path self = l.uninstallerDir / uninstall;
    if (!same(module(), self) && fs::exists(self)) {
        tx.save(self, Path(L"tools") / uninstall);
        fs::remove(self);
    }
    if (o.full) {
        for (Text suffix : {L"", L"-wal", L"-shm", L"-journal"}) {
            Path path = l.db.wstring() + suffix;
            checkPath(path);
            if (fs::is_regular_file(path)) {
                tx.save(path, Path(L"data") / path.filename());
                fs::remove(path);
            }
        }
    }
    require(RegDeleteKeyW(l.machine, l.apps.c_str()) == ERROR_SUCCESS,
            "Cannot remove the Apps entry.");
    tx.undo.clear();
    for (Path folder : {L"extension", L"firefox_extension"}) {
        removeEmpty(dir / folder / L"icons");
        removeEmpty(dir / folder);
    }
    removeEmpty(dir);
    removeEmpty(l.menu);
    removeEmpty(l.updaterDir);
    if (same(module(), self)) {
        // Move the running image out of the helper folder. Its file handle
        // is released at exit; Windows can then discard the temporary copy.
        Path tmp = (l.root.empty() ? fs::temp_directory_path() : l.root / L"Temp") /
                   (L"MyDM-uninstall-" + unique() + L".tmp");
        if (MoveFileW(self.c_str(), tmp.c_str())) {
            HANDLE h = CreateFileW(tmp.c_str(), DELETE,
                                   FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
                                   nullptr, OPEN_EXISTING, FILE_FLAG_DELETE_ON_CLOSE, nullptr);
            if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
        }
    }
    removeEmpty(l.uninstallerDir);
}
} // namespace setup
