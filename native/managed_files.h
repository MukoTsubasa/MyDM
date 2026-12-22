#pragma once
// One managed payload list shared by the setup wizard and the updater.
#include <filesystem>
#include <string>
#include <vector>

namespace managed_files {
inline std::vector<std::filesystem::path> list() {
    namespace fs = std::filesystem;
    std::vector<fs::path> names{L"MyDM.exe", L"MyDMHost.exe", L"MyDMUpdater.exe",
                                L"MyDMUninstall.exe"};
    for (fs::path folder : {L"extension", L"firefox_extension"}) {
        for (auto file : {L"background.js", L"content.js", L"manifest.json",
                          L"popup.html", L"popup.js"})
            names.push_back(folder / file);
        for (auto size : {16, 32, 48, 128})
            names.push_back(folder / L"icons" / (L"icon" + std::to_wstring(size) + L".png"));
    }
    for (auto file : {L"bulk.css", L"bulk.html", L"bulk.js", L"classify.js",
                      L"hls-hook.js", L"request-watcher.js"})
        names.push_back(fs::path(L"extension") / file);
    return names;
}
} // namespace managed_files