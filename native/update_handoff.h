#pragma once
// Pure argument builder for the detached-updater handoff. main.cpp uses it to
// launch the helper and tests exercise the same function without a live app.
#include <string>
#include <vector>

namespace update_handoff {
struct Input {
    unsigned long pid = 0;
    std::string helper, target, staged, backupExe, backupDb, healthDb, targetDb;
    std::string sha256, version;
    std::wstring cwd;
    bool restart = false;
};
struct Result {
    bool ok = false;
    std::wstring failure;
    std::wstring cwd;
    std::vector<std::string> args; // arguments after the helper executable
};
inline Result build(const Input& in, bool protectedInstall) {
    Result out;
    if (protectedInstall) {
        out.failure = L"Use the setup wizard to update this protected installation.";
        return out;
    }
    if (in.helper.empty() || in.target.empty() || in.version.empty() ||
            in.sha256.empty() || in.cwd.empty()) {
        out.failure = L"The update handoff is incomplete.";
        return out;
    }
    out.args = {"--pid", std::to_string(in.pid),
                "--staged", in.staged,
                "--target", in.target,
                "--backup-exe", in.backupExe,
                "--backup-db", in.backupDb,
                "--health-db", in.healthDb,
                "--sha256", in.sha256,
                "--target-db", in.targetDb,
                "--full-package", in.version};
    if (in.restart) out.args.push_back("--restart");
    out.cwd = in.cwd;
    out.ok = true;
    return out;
}
} // namespace update_handoff