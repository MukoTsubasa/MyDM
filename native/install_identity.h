#pragma once
// Embedded installation identity (RT_RCDATA 4200) shared by setup, updater
// and the app. The binary is only ever mapped as data: it is never executed.
#include <windows.h>
#include "json.h"
#include <filesystem>
#include <string>

namespace install_identity {
constexpr WORD resourceId = 4200;
constexpr size_t maximumSize = 8192;

struct Identity {
    bool valid = false;
    std::wstring product, version, channel, edition, extensionId;
};

inline std::wstring widen(const std::string& text) {
    if (text.empty()) return {};
    int length = MultiByteToWideChar(CP_UTF8, 0, text.data(), int(text.size()), nullptr, 0);
    if (length <= 0) return {};
    std::wstring result(size_t(length), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text.data(), int(text.size()), result.data(), length);
    return result;
}

inline Identity parse(const char* data, size_t size) {
    Identity identity;
    if (!data || size == 0 || size > maximumSize) return identity;
    Json record;
    if (!JsonParser(std::string(data, size)).parse(record)) return identity;
    identity.product = widen(record.string("product"));
    identity.version = widen(record.string("version"));
    identity.channel = widen(record.string("channel"));
    identity.edition = widen(record.string("edition"));
    identity.extensionId = widen(record.string("extension_id"));
    identity.valid = identity.product == L"MyDM" && !identity.version.empty();
    return identity;
}

inline Identity read(const std::filesystem::path& binary) {
    Identity identity;
    HMODULE module = LoadLibraryExW(binary.c_str(), nullptr,
        LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE);
    if (!module) return identity;
    HRSRC resource = FindResourceW(module, MAKEINTRESOURCEW(resourceId),
                                   MAKEINTRESOURCEW(10)); // RT_RCDATA
    if (resource) {
        HGLOBAL loaded = LoadResource(module, resource);
        const char* data = loaded ? static_cast<const char*>(LockResource(loaded)) : nullptr;
        identity = parse(data, size_t(SizeofResource(module, resource)));
    }
    FreeLibrary(module);
    return identity;
}

inline bool semver(const std::wstring& version) {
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
inline bool validExtensionId(const std::wstring& id) {
    return id.size() == 32 &&
           id.find_first_not_of(L"abcdefghijklmnop") == std::wstring::npos;
}
inline bool native(const Identity& identity) {
    return identity.valid && semver(identity.version) &&
           identity.edition == L"native-preview" && identity.channel == L"beta";
}

} // namespace install_identity
