#pragma once

// Pure decision helpers for a future native updater. No network, file I/O,
// process launch, registry, extension/host-registration, or installer code
// lives here: callers supply observed facts (parsed manifest, actual staged
// size/hash, signature-verifier verdict, backup markers, running-process
// facts) and this header only decides whether the next step is allowed.
//
// Fail-closed contract:
//  * anything malformed, missing, downgraded, same-version, on the wrong
//    channel/architecture, over plain HTTP, or unverified when a signature
//    is required is rejected;
//  * a placeholder signature/key (or an unverified required signature)
//    never passes;
//  * install requires a previous known-good exe backup AND db backup;
//  * rollback requires those same known-good markers;
//  * overwriting a running exe and switching extension/host registration
//    are always forbidden as part of an update.
//
// This is deliberately stricter than the legacy Python local-feed checker
// (app/updater.py), which accepts a local package name, zeroes malformed
// version parts, and treats bad size/hash as hard errors only after a
// version/channel match. Only a local native beta feed may name a sibling
// ZIP without an HTTPS URL. Network feeds always require HTTPS.

#include "json.h"

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace update_parity {

inline constexpr std::int64_t kSupportedSchema = 1;
inline constexpr std::int64_t kMaxPackageSizeBytes = std::int64_t{4} << 30;

// ---------------------------------------------------------------------------
// Small string helpers (pure)
// ---------------------------------------------------------------------------

inline std::string lower_ascii(std::string s) {
    for (char& c : s)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return s;
}
inline std::string trim(const std::string& s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}
inline bool contains_control_or_space(const std::string& s) {
    for (unsigned char c : s)
        if (c <= 32 || c == 127) return true;
    return false;
}
inline bool is_placeholder_token(const std::string& raw) {
    std::string s = lower_ascii(trim(raw));
    return s.empty() || s == "todo" || s == "placeholder" || s == "changeme" ||
           s == "change-me" || s == "replace-me" || s == "replace_me" ||
           s == "your-key-id" || s == "your_key_id" || s == "none" ||
           s == "null" || s == "test" || s == "example" || s == "sample" ||
           s == "dummy" || s == "xxx" || s.size() < 4;
}

// ---------------------------------------------------------------------------
// Versions: 1-4 dotted numeric components, strictly parsed.
// Unlike app/version.py parse_version (which zeroes bad parts and truncates
// to 3 components), malformed input is rejected, never silently coerced.
// ---------------------------------------------------------------------------

struct Version {
    std::int64_t parts[4] = {0, 0, 0, 0};
    int count = 0;
};
inline std::optional<Version> parse_version(const std::string& raw) {
    std::string s = trim(raw);
    if (s.empty() || contains_control_or_space(s)) return std::nullopt;
    Version v;
    size_t pos = 0;
    while (pos <= s.size()) {
        size_t dot = s.find('.', pos);
        std::string piece = s.substr(pos, dot == std::string::npos ? dot : dot - pos);
        if (piece.empty() || piece.size() > 9 || v.count >= 4) return std::nullopt;
        std::int64_t n = 0;
        for (char c : piece) {
            if (c < '0' || c > '9') return std::nullopt;
            n = n * 10 + (c - '0');
        }
        v.parts[v.count++] = n;
        if (dot == std::string::npos) break;
        pos = dot + 1;
        if (pos > s.size()) return std::nullopt; // trailing dot
    }
    if (v.count == 0) return std::nullopt;
    return v;
}
inline int compare_version(const Version& a, const Version& b) {
    for (int i = 0; i < 4; ++i) {
        if (a.parts[i] != b.parts[i]) return a.parts[i] < b.parts[i] ? -1 : 1;
    }
    return 0;
}
inline bool version_token_valid(const std::string& s) {
    return parse_version(s).has_value();
}

// Channel / architecture tokens: lowercase [a-z0-9._-], 1..64 chars.
inline bool valid_token(const std::string& s) {
    if (s.empty() || s.size() > 64) return false;
    for (char c : s) {
        bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                  c == '.' || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

// SHA-256: exactly 64 hex chars; normalized to lowercase.
inline std::optional<std::string> normalize_sha256(const std::string& raw) {
    std::string s = trim(raw);
    if (s.size() != 64) return std::nullopt;
    for (char c : s) {
        bool ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
                  (c >= 'A' && c <= 'F');
        if (!ok) return std::nullopt;
    }
    return lower_ascii(s);
}
inline bool valid_sha256(const std::string& s) {
    return normalize_sha256(s).has_value();
}

// HTTPS-only download URL: no userinfo, no whitespace/control/backslash,
// explicit host, optional valid port. Plain http and relative URLs fail.
inline bool valid_https_url(const std::string& raw) {
    std::string s = trim(raw);
    if (s.empty() || trim(raw) != raw) return false;
    if (contains_control_or_space(s) || s.find('\\') != std::string::npos)
        return false;
    std::string low = lower_ascii(s);
    if (low.rfind("https://", 0) != 0) return false;
    size_t begin = 8;
    size_t end = s.find_first_of("/?#", begin);
    if (end == std::string::npos) end = s.size();
    std::string authority = s.substr(begin, end - begin);
    if (authority.empty() || authority.find('@') != std::string::npos)
        return false; // userinfo is never accepted
    std::string host = authority, port;
    if (!authority.empty() && authority.front() == '[') {
        size_t close = authority.find(']');
        if (close == std::string::npos || close == 1) return false;
        host = authority.substr(1, close - 1);
        if (close + 1 < authority.size()) {
            if (authority[close + 1] != ':') return false;
            port = authority.substr(close + 2);
        }
        if (host.find(':') == std::string::npos) return false;
    } else {
        size_t colon = authority.find(':');
        if (colon != std::string::npos) {
            if (authority.find(':', colon + 1) != std::string::npos) return false;
            host = authority.substr(0, colon);
            port = authority.substr(colon + 1);
        }
        if (host.empty() || host.front() == '.' || host.back() == '.' ||
            host.front() == '-' || host.back() == '-')
            return false;
        for (char c : host) {
            bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                      (c >= '0' && c <= '9') || c == '.' || c == '-';
            if (!ok) return false;
        }
    }
    if (!port.empty()) {
        if (port.size() > 5) return false;
        long n = 0;
        for (char c : port) {
            if (c < '0' || c > '9') return false;
            n = n * 10 + (c - '0');
        }
        if (n < 1 || n > 65535) return false;
    }
    // Fragment is meaningless for a download and usually hides smuggling.
    if (s.find('#') != std::string::npos) return false;
    return true;
}
inline std::string url_basename(const std::string& url) {
    std::string path = url.substr(0, url.find_first_of("?#"));
    size_t slash = path.find_last_of('/');
    return slash == std::string::npos ? path : path.substr(slash + 1);
}

// Package must be a bare .zip basename: no directories, traversal, drive,
// trailing dot/space, or control characters (stricter than the Python
// basename() behaviour, which silently strips directories).
inline bool valid_package_name(const std::string& raw) {
    if (raw.empty() || raw.size() > 255 || trim(raw) != raw) return false;
    if (raw == "." || raw == ".." || raw.back() == '.' || raw.back() == ' ')
        return false;
    if (contains_control_or_space(raw)) return false;
    for (char c : raw)
        if (c == '/' || c == '\\' || c == ':') return false;
    std::string low = lower_ascii(raw);
    return low.size() > 4 && low.rfind(".zip") == low.size() - 4 &&
           low.substr(0, low.size() - 4).find("..") == std::string::npos;
}

// ---------------------------------------------------------------------------
// Manifest
// ---------------------------------------------------------------------------

enum class SignatureVerification { not_checked, verified, failed, placeholder_key };

struct Manifest {
    std::int64_t schema = 0;
    std::string version;
    std::string min_version; // empty means "0.0.0" (Python default)
    std::string channel;
    std::string architecture;
    std::string package;      // bare .zip basename
    std::string download_url;
    std::string sha256;
    std::int64_t size = 0;
    bool has_size = false;
    std::string signature;
    std::string signature_key_id;
    std::string notes;
    std::string published;
    bool local_beta = false; // transport fact, never parsed from the manifest
};

struct Expected {
    std::string current_version;
    std::string channel;
    std::string architecture;
    bool signature_required = false;
    std::string trusted_key_id; // empty = any non-placeholder key id
};

enum class RejectReason {
    none,
    unsupported_schema,
    invalid_version,
    invalid_current_version,
    invalid_min_version,
    below_minimum,
    channel_mismatch,
    architecture_mismatch,
    invalid_download_url,
    invalid_package_name,
    invalid_sha256,
    invalid_size,
    signature_required_missing,
    signature_placeholder_key,
    signature_untrusted_key,
    signature_not_verified,
    signature_failed,
    downgrade,
    same_version,
    missing_package,
    size_mismatch,
    hash_mismatch,
};

inline bool local_beta_package(const Manifest& m, const Expected& e) {
    return m.local_beta && m.channel == "beta" && e.channel == "beta" &&
           !e.signature_required && e.trusted_key_id.empty() &&
           m.signature.empty() && m.signature_key_id.empty() &&
           m.download_url.empty() && version_token_valid(m.version) &&
           m.package == "MyDMNative-" + m.version + ".zip";
}

inline RejectReason signature_reject(const Manifest& m, const Expected& e,
                                     SignatureVerification v) {
    if (v == SignatureVerification::failed)
        return RejectReason::signature_failed;
    if (v == SignatureVerification::not_checked && local_beta_package(m, e))
        return RejectReason::none;
    if (v == SignatureVerification::placeholder_key ||
        is_placeholder_token(m.signature_key_id) ||
        is_placeholder_token(m.signature))
        return RejectReason::signature_placeholder_key;
    if (!e.trusted_key_id.empty() &&
        lower_ascii(trim(m.signature_key_id)) != lower_ascii(trim(e.trusted_key_id)))
        return RejectReason::signature_untrusted_key;
    if (e.signature_required) {
        if (trim(m.signature).empty() || trim(m.signature_key_id).empty())
            return RejectReason::signature_required_missing;
        if (v != SignatureVerification::verified)
            return RejectReason::signature_not_verified;
    }
    return RejectReason::none;
}

enum class ManifestOutcome { accept, no_update, reject };
struct ManifestDecision {
    ManifestOutcome outcome = ManifestOutcome::reject;
    RejectReason reason = RejectReason::invalid_version;
    std::string normalized_sha256;
    Version candidate{};
    Version current{};
    bool accepted() const { return outcome == ManifestOutcome::accept; }
};

inline ManifestDecision validate_manifest(
        const Manifest& m, const Expected& e,
        SignatureVerification verification = SignatureVerification::not_checked) {
    ManifestDecision d;
    auto reject = [&](RejectReason r) { d.reason = r; return d; };
    if (m.schema != kSupportedSchema)
        return reject(RejectReason::unsupported_schema);
    if (!valid_token(m.channel) || !valid_token(e.channel) ||
        m.channel != e.channel)
        return reject(RejectReason::channel_mismatch);
    if (!valid_token(m.architecture) || !valid_token(e.architecture) ||
        m.architecture != e.architecture)
        return reject(RejectReason::architecture_mismatch);
    auto current = parse_version(e.current_version);
    if (!current) return reject(RejectReason::invalid_current_version);
    auto candidate = parse_version(m.version);
    if (!candidate) return reject(RejectReason::invalid_version);
    d.current = *current;
    d.candidate = *candidate;
    Version minimum{};
    if (!trim(m.min_version).empty()) {
        auto parsed = parse_version(m.min_version);
        if (!parsed) return reject(RejectReason::invalid_min_version);
        minimum = *parsed;
    }
    if (compare_version(*current, minimum) < 0)
        return reject(RejectReason::below_minimum);
    int cmp = compare_version(*candidate, *current);
    if (cmp < 0) return reject(RejectReason::downgrade);
    if (cmp == 0) {
        d.outcome = ManifestOutcome::no_update;
        d.reason = RejectReason::same_version;
        return d;
    }
    if (!valid_https_url(m.download_url) && !local_beta_package(m, e))
        return reject(RejectReason::invalid_download_url);
    if (!valid_package_name(m.package))
        return reject(RejectReason::invalid_package_name);
    if (!trim(m.package).empty() && !url_basename(m.download_url).empty() &&
        lower_ascii(url_basename(m.download_url)) != lower_ascii(m.package))
        return reject(RejectReason::invalid_package_name);
    auto digest = normalize_sha256(m.sha256);
    if (!digest) return reject(RejectReason::invalid_sha256);
    d.normalized_sha256 = *digest;
    if (!m.has_size || m.size <= 0 || m.size > kMaxPackageSizeBytes)
        return reject(RejectReason::invalid_size);
    RejectReason sig = signature_reject(m, e, verification);
    if (sig != RejectReason::none) return reject(sig);
    d.outcome = ManifestOutcome::accept;
    d.reason = RejectReason::none;
    return d;
}

// Parse a manifest JSON object (pure; caller owns the text). Known fields
// with the wrong type fail the parse instead of being coerced. Unknown
// fields are ignored so schema-1 feeds can add notes-only metadata.
inline bool parse_json_int(const Json* j, std::int64_t& out) {
    if (!j) return false;
    if (j->type == Json::Type::number) {
        if (j->text.find_first_of(".eE") != std::string::npos) return false;
        try {
            size_t used = 0;
            long long v = std::stoll(j->text, &used);
            if (used != j->text.size()) return false;
            out = v;
            return true;
        } catch (...) { return false; }
    }
    if (j->type == Json::Type::string) {
        std::string s = trim(j->text);
        if (s.empty()) return false;
        bool neg = s[0] == '-';
        size_t i = neg ? 1 : 0;
        if (i >= s.size()) return false;
        std::int64_t v = 0;
        for (; i < s.size(); ++i) {
            if (s[i] < '0' || s[i] > '9') return false;
            v = v * 10 + (s[i] - '0');
            if (v > kMaxPackageSizeBytes * 4) return false;
        }
        out = neg ? -v : v;
        return true;
    }
    return false;
}
inline bool manifest_from_json(const Json& root, Manifest& out) {
    if (root.type != Json::Type::object) return false;
    Manifest m;
    auto get_str = [&](const char* key, std::string& dst, bool* present = nullptr) {
        const Json* v = root.get(key);
        if (present) *present = v != nullptr;
        if (!v) return true;
        if (v->type != Json::Type::string) return false;
        dst = v->text;
        return true;
    };
    if (const Json* v = root.get("schema")) {
        if (v->type != Json::Type::number || !parse_json_int(v, m.schema))
            return false; // schema is never coerced from a string
    }
    if (const Json* v = root.get("size")) {
        if (!parse_json_int(v, m.size)) return false;
        m.has_size = true;
    }
    if (!get_str("version", m.version)) return false;
    if (!get_str("min_version", m.min_version)) return false;
    if (!get_str("channel", m.channel)) return false;
    if (!get_str("architecture", m.architecture) &&
        !get_str("arch", m.architecture)) return false;
    if (!get_str("package", m.package)) return false;
    if (!get_str("download_url", m.download_url)) {
        std::string alt;
        if (!get_str("url", alt)) return false;
        if (m.download_url.empty()) m.download_url = alt;
    }
    if (!get_str("sha256", m.sha256)) return false;
    if (!get_str("signature", m.signature)) return false;
    if (!get_str("signature_key_id", m.signature_key_id)) {
        std::string alt;
        if (!get_str("key_id", alt)) return false;
        if (m.signature_key_id.empty()) m.signature_key_id = alt;
    }
    if (!get_str("notes", m.notes)) return false;
    if (!get_str("published", m.published)) return false;
    out = std::move(m);
    return true;
}
inline bool manifest_from_json_text(const std::string& text, Manifest& out) {
    Json root;
    if (!JsonParser(text).parse(root)) return false;
    return manifest_from_json(root, out);
}

// ---------------------------------------------------------------------------
// Staged download verification (caller supplies measured facts)
// ---------------------------------------------------------------------------

struct StagedPackage {
    bool exists = false;
    std::int64_t actual_size = 0;
    std::string actual_sha256;
    SignatureVerification signature = SignatureVerification::not_checked;
};
struct StageDecision {
    bool allowed = false;
    RejectReason reason = RejectReason::missing_package;
};
inline StageDecision verify_staged(const Manifest& m, const StagedPackage& s,
                                   const Expected& e) {
    StageDecision d;
    if (!s.exists) { d.reason = RejectReason::missing_package; return d; }
    auto expected_hash = normalize_sha256(m.sha256);
    if (!expected_hash) { d.reason = RejectReason::invalid_sha256; return d; }
    if (!m.has_size || m.size <= 0) { d.reason = RejectReason::invalid_size; return d; }
    if (s.actual_size != m.size) { d.reason = RejectReason::size_mismatch; return d; }
    auto actual = normalize_sha256(s.actual_sha256);
    if (!actual) { d.reason = RejectReason::invalid_sha256; return d; }
    if (*actual != *expected_hash) { d.reason = RejectReason::hash_mismatch; return d; }
    RejectReason sig = signature_reject(m, e, s.signature);
    if (sig != RejectReason::none) { d.reason = sig; return d; }
    d.allowed = true;
    d.reason = RejectReason::none;
    return d;
}

// ---------------------------------------------------------------------------
// Install staging state machine (pure transition table; nullopt = illegal)
// ---------------------------------------------------------------------------

enum class Stage {
    idle, manifest_validated, downloading, downloaded, verified, staged,
    backed_up, installing, health_check_pending, completed, failed,
    rolling_back, rolled_back, rollback_failed,
};
enum class StageEvent {
    manifest_accepted, download_started, download_complete,
    verification_passed, verification_failed, staging_copied,
    backup_created, install_started, install_succeeded, health_passed,
    health_failed, failure, rollback_started, rollback_succeeded,
    rollback_failed, reset,
};
inline std::optional<Stage> next_stage(Stage from, StageEvent ev) {
    using S = Stage;
    using E = StageEvent;
    switch (ev) {
        case E::manifest_accepted:
            if (from == S::idle) return S::manifest_validated; break;
        case E::download_started:
            if (from == S::manifest_validated) return S::downloading; break;
        case E::download_complete:
            if (from == S::downloading) return S::downloaded; break;
        case E::verification_passed:
            if (from == S::downloaded) return S::verified; break;
        case E::verification_failed:
            if (from == S::downloaded) return S::failed; break;
        case E::staging_copied:
            if (from == S::verified) return S::staged; break;
        case E::backup_created:
            if (from == S::staged) return S::backed_up; break;
        case E::install_started:
            if (from == S::backed_up) return S::installing; break;
        case E::install_succeeded:
            if (from == S::installing) return S::health_check_pending; break;
        case E::health_passed:
            if (from == S::health_check_pending) return S::completed; break;
        case E::health_failed:
            if (from == S::health_check_pending) return S::failed; break;
        case E::failure:
            if (from == S::downloading || from == S::downloaded ||
                from == S::verified || from == S::staged ||
                from == S::backed_up || from == S::installing ||
                from == S::health_check_pending)
                return S::failed;
            break;
        case E::rollback_started:
            if (from == S::failed) return S::rolling_back; break;
        case E::rollback_succeeded:
            if (from == S::rolling_back) return S::rolled_back; break;
        case E::rollback_failed:
            if (from == S::rolling_back) return S::rollback_failed; break;
        case E::reset:
            if (from == S::completed || from == S::failed ||
                from == S::rolled_back || from == S::rollback_failed)
                return S::idle;
            break;
    }
    return std::nullopt;
}
inline bool is_terminal_stage(Stage s) {
    return s == Stage::completed || s == Stage::rolled_back ||
           s == Stage::rollback_failed;
}
inline bool is_failure_stage(Stage s) {
    return s == Stage::failed || s == Stage::rollback_failed;
}

// ---------------------------------------------------------------------------
// Backup markers, install gate, and rollback eligibility
// ---------------------------------------------------------------------------

struct BackupMarkers {
    bool exe_present = false;
    bool exe_known_good = false;   // previous exe actually ran healthy
    bool db_present = false;
    bool db_known_good = false;    // db backup completed/openable
    std::string version;           // version of the backed-up build
    std::string exe_sha256;        // optional; validated when present
    // Execution-planning identity facts. Optional for the legacy
    // install/rollback gates above (which must not retroactively reject
    // older markers), but required by validate_backup_identity()/plan
    // builders below: a backup that cannot be identified by hash+size is
    // treated as known-bad for execution planning.
    std::int64_t exe_size = 0;
    std::string db_sha256;
    std::int64_t db_size = 0;
};

enum class InstallRejectReason {
    none, wrong_stage, manifest_not_verified, staged_not_verified,
    missing_backup_exe, backup_exe_not_known_good,
    missing_db_backup, db_backup_not_known_good,
    backup_version_mismatch, invalid_backup_version,
    downgrade, same_version, invalid_candidate_version,
    would_overwrite_running_exe, forbidden_registration_switch,
};
struct InstallContext {
    Stage stage = Stage::idle;
    bool manifest_verified = false;
    bool staged_verified = false;
    BackupMarkers backup;
    std::string current_version;
    std::string candidate_version;
    bool would_overwrite_running_exe = false;
    bool switches_extension_or_host_registration = false;
};
struct InstallDecision {
    bool allowed = false;
    InstallRejectReason reason = InstallRejectReason::wrong_stage;
};
// Installing before `backed_up` (which itself requires `staged`, which
// requires `verified`) is impossible, and every marker must be present.
inline InstallDecision install_decision(const InstallContext& c) {
    InstallDecision d;
    auto reject = [&](InstallRejectReason r) { d.reason = r; return d; };
    if (c.stage != Stage::backed_up) return reject(InstallRejectReason::wrong_stage);
    if (!c.manifest_verified) return reject(InstallRejectReason::manifest_not_verified);
    if (!c.staged_verified) return reject(InstallRejectReason::staged_not_verified);
    if (!c.backup.exe_present) return reject(InstallRejectReason::missing_backup_exe);
    if (!c.backup.exe_known_good)
        return reject(InstallRejectReason::backup_exe_not_known_good);
    if (!c.backup.db_present) return reject(InstallRejectReason::missing_db_backup);
    if (!c.backup.db_known_good)
        return reject(InstallRejectReason::db_backup_not_known_good);
    if (c.switches_extension_or_host_registration)
        return reject(InstallRejectReason::forbidden_registration_switch);
    if (c.would_overwrite_running_exe)
        return reject(InstallRejectReason::would_overwrite_running_exe);
    auto current = parse_version(c.current_version);
    auto candidate = parse_version(c.candidate_version);
    auto backup = parse_version(c.backup.version);
    if (!candidate) return reject(InstallRejectReason::invalid_candidate_version);
    if (!current || !backup) return reject(InstallRejectReason::invalid_backup_version);
    if (compare_version(backup.value(), current.value()) != 0)
        return reject(InstallRejectReason::backup_version_mismatch);
    int cmp = compare_version(candidate.value(), current.value());
    if (cmp < 0) return reject(InstallRejectReason::downgrade);
    if (cmp == 0) return reject(InstallRejectReason::same_version);
    if (!c.backup.exe_sha256.empty() && !valid_sha256(c.backup.exe_sha256))
        return reject(InstallRejectReason::backup_exe_not_known_good);
    d.allowed = true;
    d.reason = InstallRejectReason::none;
    return d;
}

enum class RollbackRejectReason {
    none, no_failure, missing_backup_exe, backup_exe_not_known_good,
    missing_db_backup, db_backup_not_known_good,
    invalid_backup_version, backup_version_mismatch,
    would_overwrite_running_exe, forbidden_registration_switch,
};
struct RollbackContext {
    bool health_failed = false;
    bool install_failed = false;
    BackupMarkers backup;
    std::string expected_previous_version; // empty = any valid backup version
    std::string attempted_version;         // version being rolled back from
    bool would_overwrite_running_exe = false;
    bool switches_extension_or_host_registration = false;
};
struct RollbackDecision {
    bool eligible = false;
    RollbackRejectReason reason = RollbackRejectReason::no_failure;
};
// Rollback is only for a failed install/health check, only to a known-good
// previous build whose exe AND db backups both exist, and never while the
// target exe is running or as a vehicle to switch host/extension
// registration. Extension/host registration is untouched by rollback here.
inline RollbackDecision rollback_decision(const RollbackContext& c) {
    RollbackDecision d;
    auto reject = [&](RollbackRejectReason r) { d.reason = r; return d; };
    if (!c.health_failed && !c.install_failed)
        return reject(RollbackRejectReason::no_failure);
    if (!c.backup.exe_present) return reject(RollbackRejectReason::missing_backup_exe);
    if (!c.backup.exe_known_good)
        return reject(RollbackRejectReason::backup_exe_not_known_good);
    if (!c.backup.db_present) return reject(RollbackRejectReason::missing_db_backup);
    if (!c.backup.db_known_good)
        return reject(RollbackRejectReason::db_backup_not_known_good);
    if (c.switches_extension_or_host_registration)
        return reject(RollbackRejectReason::forbidden_registration_switch);
    if (c.would_overwrite_running_exe)
        return reject(RollbackRejectReason::would_overwrite_running_exe);
    auto backup = parse_version(c.backup.version);
    if (!backup) return reject(RollbackRejectReason::invalid_backup_version);
    if (!c.expected_previous_version.empty()) {
        auto expected = parse_version(c.expected_previous_version);
        if (!expected || compare_version(backup.value(), expected.value()) != 0)
            return reject(RollbackRejectReason::backup_version_mismatch);
    }
    if (!c.attempted_version.empty()) {
        auto attempted = parse_version(c.attempted_version);
        if (!attempted) return reject(RollbackRejectReason::invalid_backup_version);
        if (compare_version(backup.value(), attempted.value()) == 0)
            return reject(RollbackRejectReason::backup_version_mismatch);
    }
    if (!c.backup.exe_sha256.empty() && !valid_sha256(c.backup.exe_sha256))
        return reject(RollbackRejectReason::backup_exe_not_known_good);
    d.eligible = true;
    d.reason = RollbackRejectReason::none;
    return d;
}

// ---------------------------------------------------------------------------
// Execution planning (pure; still no I/O/process/registry in this header)
// ---------------------------------------------------------------------------
// The builders below turn already-decided facts (a Manifest, the caller's
// Expected/current version, a signature verdict, and backup markers) into
// an ordered, fail-closed step list an executor in main.cpp could later
// carry out. They never fetch, copy, rename, launch, or register anything:
// every step is a tagged intention with bare target names and string
// precondition tokens the executor must satisfy itself. A refused plan
// always carries zero steps, so a caller cannot accidentally execute a
// partial sequence from a rejected plan.
//
// PlanStep::stage is the Stage the executor must be in *before* the step
// runs; PlanStep::completion_event, when set, is the StageEvent that
// advances the state machine once that step (the last of its group)
// succeeds. Intermediate steps inside a group share a stage and have no
// completion event. The executor drives entry events (download_started,
// install_started) itself when it begins those steps.
// ---------------------------------------------------------------------------

inline std::string hash_prefix(const std::string& raw, size_t len = 8) {
    auto digest = normalize_sha256(raw);
    if (!digest || len == 0 || len > digest->size()) return "";
    return digest->substr(0, len);
}

// Backup filenames are deterministic decorations of the *previous* version
// plus the candidate package hash prefix: the same (version, hash) always
// yields the same names, and a different previous build or package yields
// different ones. Invalid version/hash yield "" (never a guessed name).
// These are bare filenames only; the caller chooses the backup directory
// and the live exe/db paths (the native preview database is not the
// Python app's downloads.sqlite3, and nothing here assumes otherwise).
inline std::string backup_exe_name(const std::string& version,
                                   const std::string& package_sha256) {
    auto prefix = hash_prefix(package_sha256);
    std::string v = trim(version);
    if (prefix.empty() || !parse_version(v)) return "";
    return "MyDM-backup-" + v + "-" + prefix + ".exe";
}
inline std::string backup_db_name(const std::string& version,
                                  const std::string& package_sha256) {
    auto prefix = hash_prefix(package_sha256);
    std::string v = trim(version);
    if (prefix.empty() || !parse_version(v)) return "";
    return "MyDM-backup-" + v + "-" + prefix + ".sqlite3.bak";
}

// Staging target derived from the validated package basename (never from a
// directory-bearing string). staging_dir is caller-owned: "" yields the
// bare package name, otherwise dir + "/" + name (a '/' separator is valid
// on Windows as well as POSIX; the executor owns the real join).
inline std::string staged_package_name(const Manifest& m) {
    if (valid_package_name(m.package)) return m.package;
    std::string from_url = url_basename(m.download_url);
    return valid_package_name(from_url) ? from_url : std::string{};
}
inline std::string staged_package_path(const std::string& staging_dir,
                                       const Manifest& m) {
    std::string name = staged_package_name(m);
    if (name.empty()) return "";
    std::string dir = trim(staging_dir);
    while (!dir.empty() && (dir.back() == '/' || dir.back() == '\\'))
        dir.pop_back();
    if (dir.empty()) return name;
    return dir + "/" + name;
}

enum class BackupIdentityReject {
    none, missing_backup_exe, backup_exe_not_known_good,
    missing_db_backup, db_backup_not_known_good,
    invalid_backup_version, backup_version_mismatch,
    missing_or_invalid_exe_hash, missing_exe_size,
    missing_or_invalid_db_hash, missing_db_size,
};
struct BackupIdentity {
    bool valid = false;
    BackupIdentityReject reason = BackupIdentityReject::invalid_backup_version;
};
// Stricter than the legacy gates: for execution planning a backup is only
// usable when both files are present and known-good, its version equals
// the expected previous version exactly (version equality, so "1.0" ==
// "1.0.0"), and both exe and db carry a present valid SHA-256 and size.
// Anything else is known-bad and must be recreated/rejected by the caller.
inline BackupIdentity validate_backup_identity(
        const BackupMarkers& b, const std::string& expected_previous_version) {
    BackupIdentity d;
    auto reject = [&](BackupIdentityReject r) { d.reason = r; return d; };
    if (!b.exe_present) return reject(BackupIdentityReject::missing_backup_exe);
    if (!b.exe_known_good)
        return reject(BackupIdentityReject::backup_exe_not_known_good);
    if (!b.db_present) return reject(BackupIdentityReject::missing_db_backup);
    if (!b.db_known_good)
        return reject(BackupIdentityReject::db_backup_not_known_good);
    auto backup = parse_version(b.version);
    auto expected = parse_version(expected_previous_version);
    if (!backup || !expected)
        return reject(BackupIdentityReject::invalid_backup_version);
    if (compare_version(backup.value(), expected.value()) != 0)
        return reject(BackupIdentityReject::backup_version_mismatch);
    if (!valid_sha256(b.exe_sha256))
        return reject(BackupIdentityReject::missing_or_invalid_exe_hash);
    if (b.exe_size <= 0) return reject(BackupIdentityReject::missing_exe_size);
    if (!valid_sha256(b.db_sha256))
        return reject(BackupIdentityReject::missing_or_invalid_db_hash);
    if (b.db_size <= 0) return reject(BackupIdentityReject::missing_db_size);
    d.valid = true;
    d.reason = BackupIdentityReject::none;
    return d;
}

// ---------------------------------------------------------------------------
// Health-check decision (caller-supplied facts only)
// ---------------------------------------------------------------------------

struct HealthCheckFacts {
    bool exe_launch_checked = false; // executor attempted a launch/self-test
    bool exe_launched = false;
    bool self_test_checked = false;  // executor observed the exit outcome
    bool self_test_passed = false;   // self-test exit was success (e.g. 0)
    bool db_open_checked = false;
    bool db_opens = false;
};
enum class HealthRejectReason {
    none, wrong_stage, missing_exe_launch_check, missing_self_test_check,
    missing_db_open_check, exe_launch_failed, self_test_failed, db_open_failed,
};
struct HealthDecision {
    bool complete = false;
    bool rollback_required = true; // fail-closed default
    HealthRejectReason reason = HealthRejectReason::missing_exe_launch_check;
    StageEvent next_event() const {
        return complete ? StageEvent::health_passed : StageEvent::health_failed;
    }
};
// Complete only when every check was both performed and passed, from the
// health_check_pending stage. A missing check is indistinguishable from a
// failed one by design: both require rollback. (A freshly installed exe
// that still needs its first full app launch before health can pass is
// the caller's sequencing problem, solved by driving this only after the
// self-test launch it chooses to perform.)
inline HealthDecision health_check_decision(
        const HealthCheckFacts& f, Stage stage = Stage::health_check_pending) {
    HealthDecision d;
    auto rollback = [&](HealthRejectReason r) { d.reason = r; return d; };
    if (stage != Stage::health_check_pending)
        return rollback(HealthRejectReason::wrong_stage);
    if (f.exe_launch_checked && !f.exe_launched)
        return rollback(HealthRejectReason::exe_launch_failed);
    if (f.self_test_checked && !f.self_test_passed)
        return rollback(HealthRejectReason::self_test_failed);
    if (f.db_open_checked && !f.db_opens)
        return rollback(HealthRejectReason::db_open_failed);
    if (!f.exe_launch_checked)
        return rollback(HealthRejectReason::missing_exe_launch_check);
    if (!f.self_test_checked)
        return rollback(HealthRejectReason::missing_self_test_check);
    if (!f.db_open_checked)
        return rollback(HealthRejectReason::missing_db_open_check);
    d.complete = true;
    d.rollback_required = false;
    d.reason = HealthRejectReason::none;
    return d;
}
inline StageEvent health_check_event(const HealthDecision& d) {
    return d.next_event();
}

// ---------------------------------------------------------------------------
// Staged execution plan
// ---------------------------------------------------------------------------

enum class PlanRejectReason {
    none, manifest_rejected, backup_identity_invalid, install_rejected,
    rollback_not_eligible, wrong_stage, invalid_package_hash,
    missing_staged_candidate,
};
enum class PlanStepKind {
    download_to_staging, verify_size, verify_hash, verify_signature,
    stage_verified_package, backup_current_exe, backup_current_db,
    install_by_rename, require_health_check,
};
struct PlanStep {
    PlanStepKind kind = PlanStepKind::download_to_staging;
    Stage stage = Stage::idle; // required stage before this step runs
    std::optional<StageEvent> completion_event;
    std::string target; // staging path / backup filename / candidate source
    std::vector<std::string> preconditions;
    bool overwrite_running_exe = false;
    bool switches_registration = false;
};
struct StagedPlanInput {
    Manifest manifest;
    Expected expected; // channel/arch/current/signature policy baseline
    std::string current_version; // when non-empty, overrides expected's
    SignatureVerification signature_verification =
        SignatureVerification::not_checked;
    BackupMarkers backup; // projected markers after the backup steps run
    std::string staging_dir; // "" = bare package basename target
    bool would_overwrite_running_exe = false;
    bool switches_extension_or_host_registration = false;
};
struct StagedPlan {
    bool allowed = false;
    bool local_beta = false;
    PlanRejectReason reason = PlanRejectReason::manifest_rejected;
    RejectReason manifest_reason = RejectReason::invalid_version;
    InstallRejectReason install_reason = InstallRejectReason::wrong_stage;
    BackupIdentityReject backup_reason =
        BackupIdentityReject::invalid_backup_version;
    std::vector<PlanStep> steps; // empty unless allowed
    std::string staging_path;
    std::string backup_exe_filename;
    std::string backup_db_filename;
    std::string current_version;
    std::string candidate_version;
    std::string package_sha256; // normalized
    std::int64_t package_size = 0; // manifest size, for executor fact checks
    BackupMarkers projected_backup;
};
// Refuses (zero steps) unless the manifest validates, the projected
// backup identity is known-good, and install_decision() would allow the
// projected backed_up install. The plan therefore cannot be used to
// downgrade, install a placeholder-signed/bad-hash package, install
// without backups, overwrite a running exe, or switch registration:
// those inputs yield install_rejected (or the earlier specific reason).
inline StagedPlan build_staged_plan(const StagedPlanInput& in) {
    StagedPlan p;
    Expected eff = in.expected;
    if (!trim(in.current_version).empty()) eff.current_version = in.current_version;
    p.current_version = eff.current_version;
    p.candidate_version = in.manifest.version;
    p.projected_backup = in.backup;
    auto md = validate_manifest(in.manifest, eff, in.signature_verification);
    p.local_beta = local_beta_package(in.manifest, eff);
    p.manifest_reason = md.reason;
    if (!md.accepted()) { p.reason = PlanRejectReason::manifest_rejected; return p; }
    p.package_sha256 = md.normalized_sha256;
    p.package_size = in.manifest.size;
    auto identity = validate_backup_identity(in.backup, eff.current_version);
    p.backup_reason = identity.reason;
    if (!identity.valid) {
        p.reason = PlanRejectReason::backup_identity_invalid;
        return p;
    }
    InstallContext ctx;
    ctx.stage = Stage::backed_up; // projected state after the backup steps
    ctx.manifest_verified = true;
    ctx.staged_verified = true; // projected state after the verify steps
    ctx.backup = in.backup;
    ctx.current_version = eff.current_version;
    ctx.candidate_version = in.manifest.version;
    ctx.would_overwrite_running_exe = in.would_overwrite_running_exe;
    ctx.switches_extension_or_host_registration =
        in.switches_extension_or_host_registration;
    auto id = install_decision(ctx);
    p.install_reason = id.reason;
    if (!id.allowed) { p.reason = PlanRejectReason::install_rejected; return p; }
    p.staging_path = staged_package_path(in.staging_dir, in.manifest);
    p.backup_exe_filename = backup_exe_name(eff.current_version, p.package_sha256);
    p.backup_db_filename = backup_db_name(eff.current_version, p.package_sha256);
    if (p.staging_path.empty() || p.backup_exe_filename.empty() ||
        p.backup_db_filename.empty()) {
        p.reason = PlanRejectReason::invalid_package_hash;
        return p;
    }
    using S = Stage;
    using E = StageEvent;
    auto step = [&](PlanStepKind kind, Stage stage,
                    std::optional<StageEvent> done, std::string target,
                    std::vector<std::string> pre) {
        PlanStep s;
        s.kind = kind;
        s.stage = stage;
        s.completion_event = done;
        s.target = std::move(target);
        s.preconditions = std::move(pre);
        p.steps.push_back(std::move(s));
    };
    step(PlanStepKind::download_to_staging, S::manifest_validated,
         E::download_complete, p.staging_path,
         {"stage:manifest_validated", "manifest_accepted",
          p.local_beta ? "local_beta_sibling" : "https_download_url",
          "staging_target_not_running_exe"});
    step(PlanStepKind::verify_size, S::downloaded, std::nullopt, p.staging_path,
         {"stage:downloaded", "staged_package_exists"});
    step(PlanStepKind::verify_hash, S::downloaded, std::nullopt, p.staging_path,
         {"stage:downloaded", "size_verified"});
    step(PlanStepKind::verify_signature, S::downloaded, E::verification_passed,
         p.staging_path,
          {"stage:downloaded", "hash_verified",
           p.local_beta ? "local_beta_policy" : "signature_not_placeholder"});
    step(PlanStepKind::stage_verified_package, S::verified, E::staging_copied,
         p.staging_path,
          {"stage:verified", p.local_beta ? "size_hash_verified" : "size_hash_signature_verified"});
    step(PlanStepKind::backup_current_exe, S::staged, std::nullopt,
         p.backup_exe_filename,
         {"stage:staged", "current_exe_known_good", "no_registration_switch"});
    step(PlanStepKind::backup_current_db, S::staged, E::backup_created,
         p.backup_db_filename,
         {"stage:staged", "current_db_known_good", "no_registration_switch"});
    step(PlanStepKind::install_by_rename, S::backed_up, E::install_succeeded,
         p.staging_path,
         {"stage:backed_up", "backup_known_good",
          "rename_not_overwrite_running_exe", "no_registration_switch"});
    step(PlanStepKind::require_health_check, S::health_check_pending,
         std::nullopt, p.candidate_version,
         {"stage:health_check_pending", "exe_launch_checked_and_passed",
          "self_test_checked_and_passed", "db_open_checked_and_opens"});
    p.allowed = true;
    p.reason = PlanRejectReason::none;
    p.manifest_reason = RejectReason::none;
    p.install_reason = InstallRejectReason::none;
    p.backup_reason = BackupIdentityReject::none;
    return p;
}

// ---------------------------------------------------------------------------
// Rollback execution plan
// ---------------------------------------------------------------------------

enum class RollbackStepKind {
    restore_backup_exe, restore_backup_db, clear_staged_candidate,
    mark_rolled_back,
};
struct RollbackStep {
    RollbackStepKind kind = RollbackStepKind::restore_backup_exe;
    Stage stage = Stage::failed; // required stage before this step runs
    std::optional<StageEvent> completion_event;
    std::string target; // backup filename / staged candidate / attempted ver
    std::vector<std::string> preconditions;
    bool overwrite_running_exe = false;
    bool switches_registration = false;
};
struct RollbackPlanInput {
    Stage stage = Stage::idle; // must be Stage::failed (install/health)
    bool health_failed = false;
    bool install_failed = false;
    BackupMarkers backup;
    std::string expected_previous_version; // required for plan identity
    std::string attempted_version;
    std::string package_sha256; // candidate package hash (backup naming)
    std::string staged_candidate_path; // staged download to clear
    bool would_overwrite_running_exe = false;
    bool switches_extension_or_host_registration = false;
};
struct RollbackPlan {
    bool allowed = false;
    PlanRejectReason reason = PlanRejectReason::rollback_not_eligible;
    RollbackRejectReason rollback_reason = RollbackRejectReason::no_failure;
    BackupIdentityReject backup_reason =
        BackupIdentityReject::invalid_backup_version;
    std::vector<RollbackStep> steps; // empty unless allowed
    std::string backup_exe_filename;
    std::string backup_db_filename;
    std::string expected_previous_version;
    std::string attempted_version;
};
// Allowed only from Stage::failed with an install/health failure,
// rollback_decision() eligibility, and a known-good backup identity for
// the expected previous version. Restoring never switches extension/host
// registration and never overwrites a running exe; a refused plan has
// zero steps. Backup filenames reuse the staged plan's scheme and hash,
// so pass the same package_sha256 the staged plan was built with (the
// StagedPlan carries it normalized for exactly this purpose).
inline RollbackPlan build_rollback_plan(const RollbackPlanInput& in) {
    RollbackPlan p;
    p.expected_previous_version = in.expected_previous_version;
    p.attempted_version = in.attempted_version;
    if (in.stage != Stage::failed) {
        p.reason = PlanRejectReason::wrong_stage;
        return p;
    }
    if (trim(in.staged_candidate_path).empty()) {
        p.reason = PlanRejectReason::missing_staged_candidate;
        return p;
    }
    p.backup_exe_filename =
        backup_exe_name(in.expected_previous_version, in.package_sha256);
    p.backup_db_filename =
        backup_db_name(in.expected_previous_version, in.package_sha256);
    if (p.backup_exe_filename.empty() || p.backup_db_filename.empty()) {
        p.reason = PlanRejectReason::invalid_package_hash;
        return p;
    }
    auto identity =
        validate_backup_identity(in.backup, in.expected_previous_version);
    p.backup_reason = identity.reason;
    if (!identity.valid) {
        p.reason = PlanRejectReason::backup_identity_invalid;
        return p;
    }
    RollbackContext ctx;
    ctx.health_failed = in.health_failed;
    ctx.install_failed = in.install_failed;
    ctx.backup = in.backup;
    ctx.expected_previous_version = in.expected_previous_version;
    ctx.attempted_version = in.attempted_version;
    ctx.would_overwrite_running_exe = in.would_overwrite_running_exe;
    ctx.switches_extension_or_host_registration =
        in.switches_extension_or_host_registration;
    auto rd = rollback_decision(ctx);
    p.rollback_reason = rd.reason;
    if (!rd.eligible) {
        p.reason = PlanRejectReason::rollback_not_eligible;
        return p;
    }
    using S = Stage;
    using E = StageEvent;
    auto step = [&](RollbackStepKind kind, Stage stage,
                    std::optional<StageEvent> done, std::string target,
                    std::vector<std::string> pre) {
        RollbackStep s;
        s.kind = kind;
        s.stage = stage;
        s.completion_event = done;
        s.target = std::move(target);
        s.preconditions = std::move(pre);
        p.steps.push_back(std::move(s));
    };
    step(RollbackStepKind::restore_backup_exe, S::failed, E::rollback_started,
         p.backup_exe_filename,
         {"stage:failed", "backup_identity_known_good",
          "rename_not_overwrite_running_exe", "no_registration_switch"});
    step(RollbackStepKind::restore_backup_db, S::rolling_back, std::nullopt,
         p.backup_db_filename,
         {"stage:rolling_back", "backup_identity_known_good",
          "no_registration_switch"});
    step(RollbackStepKind::clear_staged_candidate, S::rolling_back,
         std::nullopt, in.staged_candidate_path,
         {"stage:rolling_back", "staged_candidate_identified"});
    step(RollbackStepKind::mark_rolled_back, S::rolling_back,
         E::rollback_succeeded, in.attempted_version,
         {"stage:rolling_back", "restored_exe_and_db_verified_by_caller"});
    p.allowed = true;
    p.reason = PlanRejectReason::none;
    p.rollback_reason = RollbackRejectReason::none;
    p.backup_reason = BackupIdentityReject::none;
    return p;
}

// ---------------------------------------------------------------------------
// Feed sourcing and executor state mapping (pure planning; still no I/O)
// ---------------------------------------------------------------------------
// Python references being mirrored (no Python code is called here):
//  * app/updater.py:27-33 default_feed_path(): a non-empty stripped
//    config["update_feed"] wins, otherwise LATEST_PATH;
//  * app/version.py:19-20 LOCAL_DATA = $LOCALAPPDATA or ~/AppData/Local,
//    and :32-33 RELEASES_DIR/LATEST_PATH = <LOCAL_DATA>/MyDM/releases/
//    latest.json;
//  * app/updater.py:83-87 check(): feed_path or default_feed_path(config);
//  * app/updater.py:151-195 launch(): detached updater waits on --pid and,
//    on win32, is started via ShellExecuteEx "runas" because Program Files
//    is protected (a canceled elevation leaves the app intact).
// The caller supplies config/env/path strings and fetched/measured facts;
// this header performs no fetch, hashing, WinTrust, launch, or rename.
// ---------------------------------------------------------------------------

inline bool has_control_chars(const std::string& s) {
    for (unsigned char c : s)
        if (c < 32 || c == 127) return true;
    return false;
}
inline std::string strip_trailing_separators(std::string s) {
    while (!s.empty() && (s.back() == '/' || s.back() == '\\')) s.pop_back();
    return s;
}
inline std::string join_path_string(const std::string& base,
                                    const std::string& suffix) {
    std::string b = strip_trailing_separators(trim(base));
    std::string s = trim(suffix);
    while (!s.empty() && (s.front() == '/' || s.front() == '\\')) s.erase(s.begin());
    if (b.empty()) return s;
    if (s.empty()) return b;
    return b + "/" + s;
}

// <LOCALAPPDATA>/MyDM/releases/latest.json (app/version.py:32-33); when the
// caller has no LOCALAPPDATA value, the ~/AppData/Local fallback of
// app/version.py:19-20 is mirrored from a caller-supplied home path.
inline constexpr const char* kUpdateFeedConfigKey = "update_feed";
inline constexpr const char* kDefaultFeedSuffix = "MyDM/releases/latest.json";
inline std::string default_feed_location(const std::string& local_app_data,
                                         const std::string& home_dir) {
    std::string base = trim(local_app_data);
    if (base.empty() && !trim(home_dir).empty())
        base = join_path_string(home_dir, "AppData/Local");
    if (base.empty()) return "";
    return join_path_string(base, kDefaultFeedSuffix);
}

enum class FeedSourceKind { https_url, local_file, invalid };
enum class FeedSourceReject {
    none, invalid_url, unsupported_scheme, invalid_local_path, missing_base_path,
};
struct FeedSourceInput {
    std::string configured_feed; // config["update_feed"] value, may be ""
    std::string local_app_data;  // $LOCALAPPDATA value, may be ""
    std::string home_dir;        // ~ fallback base, may be ""
};
struct FeedSourceResolution {
    FeedSourceKind kind = FeedSourceKind::invalid;
    FeedSourceReject reason = FeedSourceReject::missing_base_path;
    std::string location; // resolved https URL or local path; "" when invalid
    bool configured_used = false;
};
// Mirrors default_feed_path() stripping/empty-check, with native strictness
// layered on top: an https:// configured feed must be a valid_https_url(),
// any other "://" scheme (plain http included) is invalid, and control
// characters are never accepted. Other non-empty configured strings are
// local file paths (spaces allowed, as in real Windows paths), matching
// Python's permissive local-feed acceptance for those. With no configured
// feed the location is default_feed_location() above.
inline FeedSourceResolution resolve_feed_source(const FeedSourceInput& in) {
    FeedSourceResolution d;
    std::string configured = trim(in.configured_feed);
    if (!configured.empty()) {
        d.configured_used = true;
        if (has_control_chars(configured)) {
            d.reason = FeedSourceReject::invalid_local_path;
            return d;
        }
        size_t scheme_end = configured.find("://");
        if (scheme_end != std::string::npos) {
            std::string scheme =
                lower_ascii(configured.substr(0, scheme_end));
            if (scheme == "https" && valid_https_url(configured)) {
                d.kind = FeedSourceKind::https_url;
                d.reason = FeedSourceReject::none;
                d.location = configured;
            } else if (scheme == "https") {
                d.reason = FeedSourceReject::invalid_url;
            } else {
                d.reason = FeedSourceReject::unsupported_scheme;
            }
            return d;
        }
        d.kind = FeedSourceKind::local_file;
        d.reason = FeedSourceReject::none;
        d.location = configured;
        return d;
    }
    d.location = default_feed_location(in.local_app_data, in.home_dir);
    if (d.location.empty()) {
        d.reason = FeedSourceReject::missing_base_path;
        return d;
    }
    if (has_control_chars(d.location)) {
        d.location.clear();
        d.reason = FeedSourceReject::invalid_local_path;
        return d;
    }
    d.kind = FeedSourceKind::local_file;
    d.reason = FeedSourceReject::none;
    return d;
}
inline FeedSourceResolution resolve_feed_source(
        const std::string& configured_feed, const std::string& local_app_data,
        const std::string& home_dir = "") {
    FeedSourceInput in;
    in.configured_feed = configured_feed;
    in.local_app_data = local_app_data;
    in.home_dir = home_dir;
    return resolve_feed_source(in);
}

// ---------------------------------------------------------------------------
// Feed fetch outcome mapping (caller fetched; header only classifies)
// ---------------------------------------------------------------------------

struct FeedFetchFacts {
    bool transport_ok = false; // false = unreachable (DNS/connect/TLS/IO)
    int http_status = 0;
    std::string content_type; // "" = unknown/local file: JSON parse decides
    std::string body;
    SignatureVerification signature_verification =
        SignatureVerification::not_checked;
    bool local_beta_source = false;
};
enum class FeedFetchReject {
    none, unreachable_feed, http_status_not_200, non_json_body,
    schema_mismatch, manifest_rejected,
};
struct FeedFetchDecision {
    bool accepted = false; // validate_manifest() accepted the manifest
    ManifestOutcome outcome = ManifestOutcome::reject;
    FeedFetchReject feed_reason = FeedFetchReject::unreachable_feed;
    RejectReason manifest_reason = RejectReason::invalid_version;
    Manifest manifest;
    bool has_manifest = false;
    ManifestDecision manifest_decision;
};
// Fail-closed classification order: unreachable, then non-200, then a
// present-but-non-JSON Content-Type or an unparseable body (non_json_body),
// then valid JSON that is not a schema-1 manifest object (schema_mismatch:
// non-object root, or a known field with the wrong type via
// manifest_from_json(), the same core manifest_from_json_text() uses),
// then ordinary manifest validation (manifest_rejected, with the precise
// RejectReason -- downgrade/same_version/etc. -- kept in manifest_reason
// and outcome distinguishing no_update from reject).
inline FeedFetchDecision evaluate_feed_fetch(const FeedFetchFacts& f,
                                             const Expected& e) {
    FeedFetchDecision d;
    if (!f.transport_ok) {
        d.feed_reason = FeedFetchReject::unreachable_feed;
        return d;
    }
    if (f.http_status != 200) {
        d.feed_reason = FeedFetchReject::http_status_not_200;
        return d;
    }
    std::string ct = lower_ascii(trim(f.content_type));
    if (!ct.empty() && ct.find("json") == std::string::npos) {
        d.feed_reason = FeedFetchReject::non_json_body;
        return d;
    }
    Json root;
    if (!JsonParser(f.body).parse(root)) {
        d.feed_reason = FeedFetchReject::non_json_body;
        return d;
    }
    if (root.type != Json::Type::object ||
        !manifest_from_json(root, d.manifest)) {
        d.feed_reason = FeedFetchReject::schema_mismatch;
        return d;
    }
    d.has_manifest = true;
    d.manifest.local_beta = f.local_beta_source && !root.get("download_url") &&
                            !root.get("url") && !root.get("signature") &&
                            !root.get("signature_key_id") && !root.get("key_id");
    d.manifest_decision = validate_manifest(d.manifest, e, f.signature_verification);
    d.outcome = d.manifest_decision.outcome;
    d.manifest_reason = d.manifest_decision.reason;
    if (d.manifest_decision.accepted()) {
        d.accepted = true;
        d.feed_reason = FeedFetchReject::none;
        d.manifest_reason = RejectReason::none;
    } else {
        d.feed_reason = FeedFetchReject::manifest_rejected;
    }
    return d;
}

// ---------------------------------------------------------------------------
// Executor checklist + pure advance over a StagedPlan
// ---------------------------------------------------------------------------
// An executor in main.cpp would drive Stage/next_stage() itself for the
// entry events (manifest_accepted, download_started, install_started).
// advance_executor() additionally refuses to execute any step whose turn
// has not come (requested index != next index, or stage mismatch) or whose
// per-step caller facts are missing, so a later executor cannot skip
// ahead: install_by_rename in particular requires the backed_up stage,
// produced exe+db backup markers with a known-good identity, the
// app-exited fact, and no overwrite of a running exe. Facts are observed
// *before* the step they gate: download/verify steps consume measured
// size/hash facts produced by fetching, backup steps consume the
// known-good current markers, install consumes the produced markers and
// app-exited flag, and require_health_check consumes the renamed flag
// plus passing HealthCheckFacts. advance_* never mutates its state input;
// the caller assigns decision.new_state only when allowed.

struct ExecutorFacts {
    bool downloaded_bytes_measured = false;
    std::int64_t measured_size = 0;
    bool hash_measured = false;
    std::string measured_sha256;
    SignatureVerification signature = SignatureVerification::not_checked;
    BackupMarkers backup; // caller-observed current/projected markers
    bool backup_exe_marker_produced = false;
    bool backup_db_marker_produced = false;
    bool app_exited = false; // process-exited flag for the running app
    bool install_renamed = false; // rename actually performed by caller
    bool would_overwrite_running_exe = false;
    bool switches_extension_or_host_registration = false;
    HealthCheckFacts health;
};
struct ExecutorState {
    Stage stage = Stage::idle;
    size_t next_step_index = 0;
};
inline std::optional<StageEvent> entry_event_for_step(PlanStepKind kind) {
    if (kind == PlanStepKind::download_to_staging)
        return StageEvent::download_started;
    if (kind == PlanStepKind::install_by_rename)
        return StageEvent::install_started;
    return std::nullopt;
}
inline std::vector<std::string> required_facts_for_step(PlanStepKind kind) {
    using K = PlanStepKind;
    switch (kind) {
        case K::download_to_staging:
            return {"stage:manifest_validated", "https_download_url_validated_by_plan",
                    "staging_target_not_running_exe"};
        case K::verify_size:
            return {"stage:downloaded", "downloaded_bytes_measured",
                    "measured_size_matches_manifest"};
        case K::verify_hash:
            return {"stage:downloaded", "size_verified_by_prior_step", "hash_measured",
                    "measured_sha256_matches_manifest"};
        case K::verify_signature:
            return {"stage:downloaded", "hash_verified_by_prior_step",
                    "signature_verified_by_caller", "signature_not_placeholder"};
        case K::stage_verified_package:
            return {"stage:verified", "size_hash_signature_verified_by_prior_steps"};
        case K::backup_current_exe:
            return {"stage:staged", "current_exe_known_good_marker",
                    "no_registration_switch"};
        case K::backup_current_db:
            return {"stage:staged", "backup_exe_marker_produced",
                    "current_db_known_good_marker", "no_registration_switch"};
        case K::install_by_rename:
            return {"stage:backed_up", "backup_exe_marker_produced",
                    "backup_db_marker_produced", "backup_identity_known_good",
                    "app_exited_before_rename", "rename_not_overwrite_running_exe",
                    "no_registration_switch"};
        case K::require_health_check:
            return {"stage:health_check_pending", "install_renamed_by_caller",
                    "exe_launch_checked_and_passed", "self_test_checked_and_passed",
                    "db_open_checked_and_opens"};
    }
    return {};
}
struct ExecutorStep {
    PlanStepKind kind = PlanStepKind::download_to_staging;
    Stage required_stage = Stage::idle;
    std::optional<StageEvent> entry_event;
    std::optional<StageEvent> completion_event;
    std::string target;
    std::vector<std::string> required_facts;
    std::vector<std::string> preconditions;
    bool overwrite_running_exe = false;
    bool switches_registration = false;
};
struct ExecutorChecklist {
    bool allowed = false;
    bool local_beta = false;
    PlanRejectReason reason = PlanRejectReason::manifest_rejected;
    std::vector<ExecutorStep> steps; // empty unless allowed
    std::string staging_path;
    std::string current_version;
    std::string candidate_version;
    std::string package_sha256; // normalized, copied from the plan
    std::int64_t package_size = 0;
};
inline ExecutorChecklist build_executor_checklist(const StagedPlan& plan) {
    ExecutorChecklist c;
    c.reason = plan.reason;
    c.staging_path = plan.staging_path;
    c.current_version = plan.current_version;
    c.candidate_version = plan.candidate_version;
    c.package_sha256 = plan.package_sha256;
    c.package_size = plan.package_size;
    c.local_beta = plan.local_beta;
    if (!plan.allowed || plan.steps.empty()) return c;
    for (const PlanStep& s : plan.steps) {
        ExecutorStep step;
        step.kind = s.kind;
        step.required_stage = s.stage;
        step.entry_event = entry_event_for_step(s.kind);
        step.completion_event = s.completion_event;
        step.target = s.target;
        step.required_facts = required_facts_for_step(s.kind);
        if (plan.local_beta) {
            if (s.kind == PlanStepKind::download_to_staging)
                step.required_facts = {"stage:manifest_validated", "local_beta_sibling",
                                       "staging_target_not_running_exe"};
            if (s.kind == PlanStepKind::verify_signature)
                step.required_facts = {"stage:downloaded", "hash_verified", "local_beta_policy"};
            if (s.kind == PlanStepKind::stage_verified_package)
                step.required_facts = {"stage:verified", "size_hash_verified"};
        }
        step.preconditions = s.preconditions;
        step.overwrite_running_exe = s.overwrite_running_exe;
        step.switches_registration = s.switches_registration;
        c.steps.push_back(std::move(step));
    }
    c.allowed = true;
    c.reason = PlanRejectReason::none;
    return c;
}

enum class ExecutorAdvanceReject {
    none, plan_refused, no_next_step, skip_ahead, wrong_stage,
    invalid_transition, missing_required_fact, forbidden_registration_switch,
    would_overwrite_running_exe,
};
struct ExecutorAdvanceDecision {
    bool allowed = false;
    ExecutorAdvanceReject reason = ExecutorAdvanceReject::plan_refused;
    std::string missing_fact;
    Stage from_stage = Stage::idle;
    Stage to_stage = Stage::idle;
    size_t step_index = 0;
    PlanStepKind kind = PlanStepKind::download_to_staging;
    ExecutorState new_state; // apply only when allowed
};
inline ExecutorAdvanceDecision advance_executor(
        const ExecutorChecklist& checklist, const ExecutorState& state,
        const ExecutorFacts& facts, size_t requested_step_index) {
    ExecutorAdvanceDecision d;
    d.from_stage = state.stage;
    d.to_stage = state.stage;
    d.new_state = state;
    auto refuse = [&](ExecutorAdvanceReject r, const std::string& missing = "") {
        d.reason = r;
        d.missing_fact = missing;
        return d;
    };
    if (!checklist.allowed || checklist.steps.empty())
        return refuse(ExecutorAdvanceReject::plan_refused);
    if (state.next_step_index >= checklist.steps.size())
        return refuse(ExecutorAdvanceReject::no_next_step);
    if (requested_step_index != state.next_step_index)
        return refuse(ExecutorAdvanceReject::skip_ahead);
    const ExecutorStep& step = checklist.steps[state.next_step_index];
    d.step_index = state.next_step_index;
    d.kind = step.kind;
    if (state.stage != step.required_stage)
        return refuse(ExecutorAdvanceReject::wrong_stage);
    if (facts.switches_extension_or_host_registration || step.switches_registration)
        return refuse(ExecutorAdvanceReject::forbidden_registration_switch,
                      "no_registration_switch");
    using K = PlanStepKind;
    std::optional<HealthDecision> health;
    switch (step.kind) {
        case K::download_to_staging:
            break; // the plan already validated the package source
        case K::verify_size:
            if (!facts.downloaded_bytes_measured)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "downloaded_bytes_measured");
            if (checklist.package_size <= 0 ||
                facts.measured_size != checklist.package_size)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "measured_size_matches_manifest");
            break;
        case K::verify_hash: {
            if (!facts.hash_measured)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "hash_measured");
            auto measured = normalize_sha256(facts.measured_sha256);
            if (!measured || *measured != checklist.package_sha256)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "measured_sha256_matches_manifest");
            break;
        }
        case K::verify_signature:
            if (checklist.local_beta && facts.signature == SignatureVerification::not_checked)
                break;
            if (facts.signature != SignatureVerification::verified)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "signature_verified_by_caller");
            break;
        case K::stage_verified_package:
            break; // stage:verified is only reachable via prior advances
        case K::backup_current_exe:
            if (!facts.backup.exe_present || !facts.backup.exe_known_good)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "current_exe_known_good_marker");
            break;
        case K::backup_current_db:
            if (!facts.backup_exe_marker_produced)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "backup_exe_marker_produced");
            if (!facts.backup.db_present || !facts.backup.db_known_good)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "current_db_known_good_marker");
            break;
        case K::install_by_rename:
            if (facts.would_overwrite_running_exe || step.overwrite_running_exe)
                return refuse(ExecutorAdvanceReject::would_overwrite_running_exe,
                              "rename_not_overwrite_running_exe");
            if (!facts.backup_exe_marker_produced)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "backup_exe_marker_produced");
            if (!facts.backup_db_marker_produced)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "backup_db_marker_produced");
            if (!validate_backup_identity(
                        facts.backup, checklist.current_version).valid)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "backup_identity_known_good");
            if (!facts.app_exited)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "app_exited_before_rename");
            break;
        case K::require_health_check: {
            if (!facts.install_renamed)
                return refuse(ExecutorAdvanceReject::missing_required_fact,
                              "install_renamed_by_caller");
            health = health_check_decision(facts.health, state.stage);
            if (!health->complete) {
                std::string token = "exe_launch_checked_and_passed";
                if (health->reason ==
                        HealthRejectReason::missing_self_test_check ||
                    health->reason == HealthRejectReason::self_test_failed)
                    token = "self_test_checked_and_passed";
                else if (health->reason ==
                             HealthRejectReason::missing_db_open_check ||
                         health->reason == HealthRejectReason::db_open_failed)
                    token = "db_open_checked_and_opens";
                return refuse(ExecutorAdvanceReject::missing_required_fact, token);
            }
            break;
        }
    }
    Stage cur = state.stage;
    if (step.entry_event) {
        auto entered = next_stage(cur, *step.entry_event);
        if (!entered) return refuse(ExecutorAdvanceReject::invalid_transition);
        cur = *entered;
    }
    std::optional<StageEvent> completion = step.completion_event;
    if (step.kind == K::require_health_check)
        completion = StageEvent::health_passed; // health facts passed above
    if (completion) {
        auto advanced = next_stage(cur, *completion);
        if (!advanced) return refuse(ExecutorAdvanceReject::invalid_transition);
        cur = *advanced;
    }
    d.allowed = true;
    d.reason = ExecutorAdvanceReject::none;
    d.to_stage = cur;
    d.new_state.stage = cur;
    d.new_state.next_step_index = state.next_step_index + 1;
    return d;
}
inline ExecutorAdvanceDecision advance_executor(
        const ExecutorChecklist& checklist, const ExecutorState& state,
        const ExecutorFacts& facts) {
    return advance_executor(checklist, state, facts, state.next_step_index);
}
inline ExecutorAdvanceDecision advance_executor_for_plan(
        const StagedPlan& plan, const ExecutorState& state,
        const ExecutorFacts& facts) {
    return advance_executor(build_executor_checklist(plan), state, facts);
}

// ---------------------------------------------------------------------------
// WinTrust/Authenticode verdict mapping (pure translator, no WinTrust call)
// ---------------------------------------------------------------------------
// The Python feed defines no publisher/signature scheme, so no expected
// publisher is invented here: the caller (main.cpp, via WinVerifyTrust)
// supplies chain/publisher/hash facts and whichever expected publisher it
// has configured. Every missing or false fact fails closed; only a
// checked, chain-trusted verdict with a confirmed non-placeholder
// publisher and a manifest-matching file hash maps to verified.

struct AuthenticodeFacts {
    bool checked = false; // caller actually ran WinVerifyTrust
    bool chain_trusted = false;
    std::string publisher; // observed signer/publisher, may be ""
    std::string expected_publisher; // "" = none configured
    bool publisher_matches_expected = false; // caller-asserted match fact
    bool file_hash_matches_manifest = false; // caller-asserted match fact
    std::string measured_file_sha256; // preferred when present
    std::string manifest_sha256;
};
enum class WinTrustReject {
    none, not_checked, chain_untrusted, placeholder_publisher,
    publisher_missing, publisher_mismatch, publisher_not_confirmed,
    hash_missing_or_invalid, hash_mismatch,
};
struct WinTrustVerdict {
    SignatureVerification verdict = SignatureVerification::not_checked;
    WinTrustReject reason = WinTrustReject::not_checked;
};
inline WinTrustVerdict wintrust_verdict(const AuthenticodeFacts& f) {
    WinTrustVerdict d;
    auto fail = [&](SignatureVerification v, WinTrustReject r) {
        d.verdict = v;
        d.reason = r;
        return d;
    };
    if (!f.checked) return fail(SignatureVerification::not_checked,
                                  WinTrustReject::not_checked);
    if (!f.chain_trusted)
        return fail(SignatureVerification::failed,
                    WinTrustReject::chain_untrusted);
    std::string publisher = trim(f.publisher);
    if (publisher.empty())
        return fail(SignatureVerification::failed,
                    WinTrustReject::publisher_missing);
    if (is_placeholder_token(publisher) ||
        (!trim(f.expected_publisher).empty() &&
         is_placeholder_token(f.expected_publisher)))
        return fail(SignatureVerification::placeholder_key,
                    WinTrustReject::placeholder_publisher);
    if (!trim(f.expected_publisher).empty()) {
        if (lower_ascii(publisher) !=
            lower_ascii(trim(f.expected_publisher)))
            return fail(SignatureVerification::failed,
                        WinTrustReject::publisher_mismatch);
    } else if (!f.publisher_matches_expected) {
        return fail(SignatureVerification::failed,
                    WinTrustReject::publisher_not_confirmed);
    }
    bool have_measured = !trim(f.measured_file_sha256).empty();
    bool have_manifest = !trim(f.manifest_sha256).empty();
    if (have_measured || have_manifest) {
        auto measured = normalize_sha256(f.measured_file_sha256);
        auto manifest = normalize_sha256(f.manifest_sha256);
        if (!measured || !manifest)
            return fail(SignatureVerification::failed,
                        WinTrustReject::hash_missing_or_invalid);
        if (*measured != *manifest)
            return fail(SignatureVerification::failed,
                        WinTrustReject::hash_mismatch);
    } else if (!f.file_hash_matches_manifest) {
        return fail(SignatureVerification::failed,
                    WinTrustReject::hash_missing_or_invalid);
    }
    return fail(SignatureVerification::verified, WinTrustReject::none);
}
inline SignatureVerification signature_verification_from_wintrust(
        const AuthenticodeFacts& f) {
    return wintrust_verdict(f).verdict;
}

// ---------------------------------------------------------------------------
// Elevation / PID-wait planning (pure; mirrors updater.py launch())
// ---------------------------------------------------------------------------
// Python always requests elevation on win32 via ShellExecuteEx "runas"
// and always hands the detached updater a --pid to wait on. This planner
// keeps that shape available but lets a caller-supplied writable check
// skip elevation for per-user installs, and refuses an *immediate*
// rename over a running target exe: the plan may proceed only with a
// wait for that process to exit first. Path equality is Windows-style
// (case-insensitive, '/' == '\\', "." segments dropped); the caller owns
// realpath/GetFullPathName canonicalisation beyond that.

inline std::string normalize_windows_path_for_compare(const std::string& raw) {
    std::string s = lower_ascii(trim(raw));
    for (char& c : s)
        if (c == '\\') c = '/';
    std::string out;
    size_t i = 0;
    while (i < s.size()) {
        size_t slash = s.find('/', i);
        std::string seg = s.substr(i, slash == std::string::npos
                                          ? std::string::npos
                                          : slash - i);
        if (!seg.empty() && seg != ".") {
            if (!out.empty()) out.push_back('/');
            out += seg;
        } else if (out.empty() && i == 0 && slash != std::string::npos) {
            out = "/"; // leading separator (rooted/UNC spelling)
        }
        if (slash == std::string::npos) break;
        i = slash + 1;
    }
    if (out.empty() && !s.empty() && s.front() == '/') out = "/";
    return out;
}
inline bool windows_paths_equal(const std::string& a, const std::string& b) {
    std::string na = normalize_windows_path_for_compare(a);
    std::string nb = normalize_windows_path_for_compare(b);
    return !na.empty() && na == nb;
}

struct ElevationWaitInput {
    bool install_dir_writable_checked = false;
    bool install_dir_writable = false;
    std::string running_exe_path; // "" = no running exe observed
    std::string target_exe_path;  // install target exe, required
    bool immediate_rename_requested = false;
};
enum class ElevationWaitReject {
    none, invalid_target_path, would_overwrite_running_exe,
};
struct ElevationWaitDecision {
    bool allowed = false; // may proceed (possibly after wait/elevation)
    bool elevation_required = true; // fail-closed default
    bool wait_required = false;
    bool immediate_rename_allowed = false;
    bool would_overwrite_running_exe = false;
    ElevationWaitReject reason = ElevationWaitReject::invalid_target_path;
    std::string running_exe_path;
    std::string target_exe_path;
};
inline ElevationWaitDecision elevation_wait_decision(
        const ElevationWaitInput& in) {
    ElevationWaitDecision d;
    d.running_exe_path = trim(in.running_exe_path);
    d.target_exe_path = trim(in.target_exe_path);
    // Fail closed: elevation is required unless the caller actually
    // checked and found the install dir writable.
    d.elevation_required =
        !(in.install_dir_writable_checked && in.install_dir_writable);
    if (d.target_exe_path.empty() || has_control_chars(in.target_exe_path)) {
        d.reason = ElevationWaitReject::invalid_target_path;
        return d;
    }
    if (!d.running_exe_path.empty() &&
        windows_paths_equal(d.running_exe_path, d.target_exe_path)) {
        d.wait_required = true;
        d.would_overwrite_running_exe = true;
        if (in.immediate_rename_requested) {
            d.reason = ElevationWaitReject::would_overwrite_running_exe;
            return d; // refused: never rename over a running exe now
        }
        d.allowed = true; // proceed only after waiting for it to exit
        d.reason = ElevationWaitReject::none;
        return d;
    }
    d.allowed = true;
    d.immediate_rename_allowed = true;
    d.reason = ElevationWaitReject::none;
    return d;
}

} // namespace update_parity
