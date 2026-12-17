#pragma once

// Sounds + SHA-256 checksum helpers (header-only), mirroring the live
// Python behaviour:
//   * Options Sounds tab: app/dialogs.py:248-266 (browse filter "*.wav",
//     label "Select short .wav files. Sounds are optional."), persisted at
//     dialogs.py:390-391 as {"completed": <stripped>, "error": <stripped>}.
//   * Playback: core/sounds.py:9-22 -- config["sounds"][event], falsy or
//     non-file => False (no-op), otherwise winsound.PlaySound(path,
//     SND_FILENAME | SND_ASYNC) on win32, exceptions => False.
//   * Played on status transitions only: app/main.py:2693-2700 -- previous
//     status known (is not None), changed to "completed"/"error".
//   * Checksum: core/downloader.py:1160-1168 (_finalize) hashes the
//     finished file with hashlib.new(algorithm) (first key of the task's
//     checksum dict), stores checksum_result = "<algorithm>:<lowerhex>"
//     (downloader.py:294 to_dict), and raises on mismatch before the file
//     is moved into place. The completion popup (app/main.py:716-718) only
//     SHOWS a "Verify checksum" button when checksum_result is truthy; its
//     handler (app/main.py:759-762) shows "Verified: <checksum_result>"
//     and destroys the popup. It does NOT recompute anything -- there is
//     no sidecar file and no user-pasted expected value in the popup.
//     This header therefore provides both halves explicitly: the
//     finalize-time compute/verify (SHA-256 only; Python's hashlib call is
//     algorithm-generic, see compute note below) and the popup's
//     display-only "Verified: ..." text built from a stored result string.
//
// Link requirements for a TU including this header:
//   winmm.lib    (PlaySoundW)  -- NOT yet in native/build.ps1; add -lwinmm.
//   bcrypt.lib   (BCrypt SHA-256) -- already in native/build.ps1 (-lbcrypt).
// Define MYDM_SOUNDS_CHECKSUM_NO_WINMM before including to compile the
// play_* functions as fail-silent no-ops that return false (no -lwinmm
// needed, e.g. for link-only probes); the real PlaySoundW path is the
// default. json.h (same directory) is used for the settings-JSON parser.
//
// Native settings keys (wave-1 Options dialog, native/main.cpp): the
// native app persists the two paths as SEPARATE settings
// "sound_completed" / "sound_error" (main.cpp load :6670-6671, save
// :6742-6743), not as one "sounds" JSON value. Python's config and the
// migration layer (native/python_migration.h:774-800) use the single
// "sounds" JSON object {"completed": ..., "error": ...}. Both shapes are
// supported here: SoundSettings is built from either (see FromPair /
// FromSoundsJson / FromConfigJson below); the integrator decides which
// key(s) to read -- wave-1 keys are authoritative when non-empty.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <bcrypt.h>
#ifndef MYDM_SOUNDS_CHECKSUM_NO_WINMM
#include <mmsystem.h>
#endif

#include "json.h"

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>

namespace sounds_checksum {

// ---------------------------------------------------------------------------
// Small string helpers (own names; no main.cpp dependency)
// ---------------------------------------------------------------------------

inline std::string trim_text(std::string_view value) {
    size_t first = 0;
    while (first < value.size() &&
           (value[first] == ' ' || value[first] == '\t' ||
            value[first] == '\r' || value[first] == '\n'))
        ++first;
    size_t last = value.size();
    while (last > first &&
           (value[last - 1] == ' ' || value[last - 1] == '\t' ||
            value[last - 1] == '\r' || value[last - 1] == '\n'))
        --last;
    return std::string(value.substr(first, last - first));
}

inline std::string lower_text(std::string_view value) {
    std::string out(value);
    for (char& ch : out)
        if (ch >= 'A' && ch <= 'Z') ch = char(ch - 'A' + 'a');
    return out;
}

inline std::wstring utf8_to_wide(std::string_view value) {
    if (value.empty()) return {};
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                                int(value.size()), nullptr, 0);
    unsigned code = CP_UTF8;
    if (n <= 0) {  // tolerate legacy ANSI paths already stored unconverted
        code = CP_ACP;
        n = MultiByteToWideChar(code, 0, value.data(), int(value.size()),
                                nullptr, 0);
        if (n <= 0) return {};
    }
    std::wstring out(size_t(n), L'\0');
    MultiByteToWideChar(code, code == CP_UTF8 ? MB_ERR_INVALID_CHARS : 0,
                        value.data(), int(value.size()), out.data(), n);
    return out;
}

inline std::string wide_to_utf8(std::wstring_view value) {
    if (value.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                                nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string out(size_t(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), int(value.size()),
                        out.data(), n, nullptr, nullptr);
    return out;
}

inline bool file_is_regular_file(const std::wstring& path) {
    if (path.empty()) return false;
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES &&
           (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0;
}
inline bool file_is_regular_file(std::string_view utf8_path) {
    return file_is_regular_file(utf8_to_wide(utf8_path));
}

// ---------------------------------------------------------------------------
// Sounds: settings model {completed, error}
// Python shape: config["sounds"] == {"completed": path, "error": path}
// (dialogs.py:390-391; every value already .strip()'ed on save).
// ---------------------------------------------------------------------------

enum class SoundEvent { none, completed, error };

inline const char* sound_event_name(SoundEvent event) {
    // The exact config keys core/sounds.py:12 looks up.
    switch (event) {
        case SoundEvent::completed: return "completed";
        case SoundEvent::error: return "error";
        case SoundEvent::none: return "";
    }
    return "";
}

struct SoundSettings {
    std::string completed;  // UTF-8 path, trimmed; "" = disabled (no-op)
    std::string error;
};

// Native wave-1 setting keys carrying the same two paths separately.
inline constexpr const char* kKeySoundCompleted = "sound_completed";
inline constexpr const char* kKeySoundError = "sound_error";
// Python/migration single-value key: a "sounds" JSON object string.
inline constexpr const char* kKeySoundsJson = "sounds";

// Trim both paths (dialogs.py:390-391 strips on save; do it on load too so
// a hand-edited settings value cannot smuggle a leading space into a path).
// Extension is NOT enforced here: core/sounds.py checks only isfile(), so a
// non-.wav path that exists is still played. is_wav_path() is advisory.
inline SoundSettings normalize_sound_settings(SoundSettings settings) {
    settings.completed = trim_text(settings.completed);
    settings.error = trim_text(settings.error);
    return settings;
}

inline SoundSettings sound_settings_from_pair(std::string completed,
                                              std::string error) {
    return normalize_sound_settings(SoundSettings{std::move(completed),
                                                  std::move(error)});
}

inline bool is_wav_path(std::string_view path) {
    std::string lower = lower_text(trim_text(path));
    return lower.size() > 4 && lower.compare(lower.size() - 4, 4, ".wav") == 0;
}

// No master on/off switch exists in Python: an event's sound is enabled
// iff its configured path is non-empty after trimming (sounds.py:13-14).
inline bool sound_enabled_for(const SoundSettings& settings, SoundEvent event) {
    switch (event) {
        case SoundEvent::completed: return !trim_text(settings.completed).empty();
        case SoundEvent::error: return !trim_text(settings.error).empty();
        case SoundEvent::none: return false;
    }
    return false;
}

inline bool any_sound_enabled(const SoundSettings& settings) {
    return sound_enabled_for(settings, SoundEvent::completed) ||
           sound_enabled_for(settings, SoundEvent::error);
}

// Mirrors sounds.py:11-12 selection; SoundEvent::none selects nothing.
inline const std::string& sound_path_for_event(const SoundSettings& settings,
                                               SoundEvent event) {
    static const std::string kEmpty;
    switch (event) {
        case SoundEvent::completed: return settings.completed;
        case SoundEvent::error: return settings.error;
        case SoundEvent::none: return kEmpty;
    }
    return kEmpty;
}

// --- settings JSON ---------------------------------------------------------

struct SoundsParseResult {
    SoundSettings settings;
    bool ok = false;       // JSON was a usable sounds value (or absent)
    bool present = false;  // a "sounds" value was present at all
};

namespace detail {
inline SoundSettings settings_from_json_object(const Json& object) {
    SoundSettings out;
    // Non-string entries are dropped, exactly as the migration layer does
    // (python_migration.h:784-789 warns and skips); unknown keys ignored.
    if (const Json* v = object.get("completed"))
        if (v->type == Json::Type::string) out.completed = v->text;
    if (const Json* v = object.get("error"))
        if (v->type == Json::Type::string) out.error = v->text;
    return normalize_sound_settings(out);
}
}  // namespace detail

// Parse a bare sounds value: `{"completed": "...", "error": "..."}` (the
// native "sounds" setting string from python_migration):
//   "" / whitespace / "null"  -> ok, present=false, empty (config.get
//                                ("sounds") or {} semantics, sounds.py:11)
//   object                    -> ok, present=true, string fields trimmed,
//                                non-string fields dropped to empty
//   other JSON / malformed    -> ok=false, present=true (or false if the
//                                text could not be parsed at all), empty;
//                                playback stays a no-op like sounds.py:12.
inline SoundsParseResult parse_sounds_value_json(std::string_view text) {
    SoundsParseResult result;
    std::string trimmed = trim_text(text);
    if (trimmed.empty() || trimmed == "null") {
        result.ok = true;
        return result;
    }
    Json root;
    std::string copy(trimmed);
    if (!JsonParser(copy).parse(root)) return result;  // ok=false
    result.present = true;
    if (root.type != Json::Type::object) return result;  // ok=false
    result.ok = true;
    result.settings = detail::settings_from_json_object(root);
    return result;
}

// Parse a whole config JSON object and read its "sounds" member
// (config["sounds"], dialogs.py:252 / sounds.py:11).
inline SoundsParseResult sounds_from_config_json(std::string_view text) {
    SoundsParseResult result;
    std::string copy(text);
    Json root;
    if (!JsonParser(copy).parse(root) || root.type != Json::Type::object)
        return result;  // ok=false
    const Json* sounds = root.get("sounds");
    if (!sounds || sounds->type == Json::Type::null) {
        result.ok = true;  // absent/`or {}`: disabled, not an error
        return result;
    }
    result.present = true;
    if (sounds->type != Json::Type::object) return result;  // ok=false
    result.ok = true;
    result.settings = detail::settings_from_json_object(*sounds);
    return result;
}

// Serialise back to the Python bare-object shape (dialogs.py:390-391 writes
// both keys, values stripped).
inline std::string sounds_to_json(const SoundSettings& settings_in) {
    SoundSettings settings = normalize_sound_settings(settings_in);
    return "{\"completed\":" + json_quote(settings.completed) +
           ",\"error\":" + json_quote(settings.error) + "}";
}

// --- event selection -------------------------------------------------------
// Pure mirror of app/main.py:2693-2700: the event fires only when a
// previous status was already known (first sighting stores the status
// silently) AND the status changed into "completed" or "error". Every
// other transition (incl. completed->completed) plays nothing.
inline SoundEvent event_for_transition(
        std::optional<std::string_view> previous, std::string_view current) {
    if (!previous || *previous == current) return SoundEvent::none;
    if (current == "completed") return SoundEvent::completed;
    if (current == "error") return SoundEvent::error;
    return SoundEvent::none;
}

inline SoundEvent event_for_transition(
        std::optional<std::wstring_view> previous, std::wstring_view current) {
    std::optional<std::string> prev_storage;
    std::optional<std::string_view> prev;
    if (previous) {
        prev_storage = wide_to_utf8(*previous);
        prev = *prev_storage;
    }
    std::string cur = wide_to_utf8(current);
    return event_for_transition(prev, cur);
}

// --- playback --------------------------------------------------------------
// Fail-silent exactly like core/sounds.py: empty path, missing/non-file
// path, or any PlaySoundW failure => false, never blocks (SND_ASYNC) and
// never crashes. Python passes SND_FILENAME|SND_ASYNC (sounds.py:18); we
// add SND_NODEFAULT so a broken/missing .wav cannot fall back to a default
// system sound instead of silence.
inline bool play_sound_file_wide(const std::wstring& path) {
    if (path.empty() || !file_is_regular_file(path)) return false;
#ifdef MYDM_SOUNDS_CHECKSUM_NO_WINMM
    (void)path;
    return false;
#else
    return PlaySoundW(path.c_str(), nullptr,
                      SND_FILENAME | SND_ASYNC | SND_NODEFAULT) != FALSE;
#endif
}

inline bool play_sound_file(std::string_view utf8_path) {
    if (trim_text(utf8_path).empty()) return false;
    return play_sound_file_wide(utf8_to_wide(utf8_path));
}

// Direct mirror of core.sounds.play(config, event) -> bool.
inline bool play_sound(const SoundSettings& settings, SoundEvent event) {
    return play_sound_file(sound_path_for_event(settings, event));
}

inline bool play_completed_sound(const SoundSettings& settings) {
    return play_sound(settings, SoundEvent::completed);
}

inline bool play_error_sound(const SoundSettings& settings) {
    return play_sound(settings, SoundEvent::error);
}

// ---------------------------------------------------------------------------
// SHA-256 file checksum (BCrypt, streaming in 64 KiB chunks)
// Python computes with hashlib in 1 MiB blocks (downloader.py:1164); the
// digest is identical regardless of block size. Scope note: Python's
// _finalize accepts any hashlib algorithm name from the task's checksum
// dict; this header implements SHA-256 only (the algorithm the native
// updater already uses). Non-SHA-256 "<algo>:<hex>" results can still be
// parsed/displayed with the string helpers below.
// ---------------------------------------------------------------------------

enum class FileChecksumError {
    ok,
    empty_path,        // no path supplied (distinct from a 0-byte file)
    not_found,         // CreateFile: ERROR_FILE_NOT_FOUND/PATH_NOT_FOUND
    unreadable,        // any other open/read/hash failure
    cancelled,         // *cancelled flag was set before/during hashing
    invalid_expected,  // expected digest is not 64 hex chars after norm.
};

inline const char* file_checksum_error_name(FileChecksumError error) {
    switch (error) {
        case FileChecksumError::ok: return "ok";
        case FileChecksumError::empty_path: return "empty_path";
        case FileChecksumError::not_found: return "not_found";
        case FileChecksumError::unreadable: return "unreadable";
        case FileChecksumError::cancelled: return "cancelled";
        case FileChecksumError::invalid_expected: return "invalid_expected";
    }
    return "unreadable";
}

inline constexpr size_t kSha256ChunkBytes = 64 * 1024;
inline constexpr size_t kSha256HexLen = 64;

struct Sha256Result {
    bool ok = false;
    std::string hex;  // 64 lowercase hex chars when ok
    FileChecksumError error = FileChecksumError::unreadable;
    std::uint64_t bytes = 0;  // bytes hashed (0 for a valid empty file)
};

// A 0-byte file hashes successfully (hashlib does the same; the known
// e3b0c4... digest), so "empty" is reported only for an empty PATH above.
// `cancelled`, when non-null, is polled before each chunk; setting it
// aborts with FileChecksumError::cancelled and no digest.
inline Sha256Result compute_file_sha256(const std::wstring& path,
                                        const bool* cancelled = nullptr) {
    Sha256Result result;
    if (path.empty()) {
        result.error = FileChecksumError::empty_path;
        return result;
    }
    if (cancelled && *cancelled) {
        result.error = FileChecksumError::cancelled;
        return result;
    }
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
                              nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        DWORD last = GetLastError();
        result.error = (last == ERROR_FILE_NOT_FOUND ||
                        last == ERROR_PATH_NOT_FOUND)
                           ? FileChecksumError::not_found
                           : FileChecksumError::unreadable;
        return result;
    }
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    bool ok = BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM,
                                          nullptr, 0) == 0 &&
              BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) == 0;
    unsigned char buffer[kSha256ChunkBytes];
    std::uint64_t total = 0;
    FileChecksumError error = FileChecksumError::unreadable;
    while (ok) {
        if (cancelled && *cancelled) {
            ok = false;
            error = FileChecksumError::cancelled;
            break;
        }
        DWORD read = 0;
        if (!ReadFile(file, buffer, DWORD(sizeof(buffer)), &read, nullptr)) {
            ok = false;
            break;
        }
        if (read == 0) break;
        total += read;
        if (BCryptHashData(hash, buffer, read, 0) != 0) {
            ok = false;
            break;
        }
    }
    unsigned char digest[32];
    if (ok) ok = BCryptFinishHash(hash, digest, sizeof(digest), 0) == 0;
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    CloseHandle(file);
    if (!ok) {
        result.error = error;
        result.bytes = total;
        return result;
    }
    static const char* kHex = "0123456789abcdef";
    result.hex.resize(kSha256HexLen);
    for (size_t i = 0; i < sizeof(digest); ++i) {
        result.hex[2 * i] = kHex[digest[i] >> 4];
        result.hex[2 * i + 1] = kHex[digest[i] & 0xf];
    }
    result.bytes = total;
    result.error = FileChecksumError::ok;
    result.ok = true;
    return result;
}

inline Sha256Result compute_file_sha256(std::string_view utf8_path,
                                        const bool* cancelled = nullptr) {
    if (trim_text(utf8_path).empty()) {
        Sha256Result result;
        result.error = FileChecksumError::empty_path;
        return result;
    }
    return compute_file_sha256(utf8_to_wide(utf8_path), cancelled);
}

// Convenience bool+out form; hex_out is cleared on failure.
inline bool compute_file_sha256_hex(const std::wstring& path,
                                    std::string& hex_out,
                                    FileChecksumError& error_out,
                                    const bool* cancelled = nullptr) {
    Sha256Result result = compute_file_sha256(path, cancelled);
    hex_out = result.ok ? result.hex : std::string();
    error_out = result.error;
    return result.ok;
}

inline bool compute_file_sha256_hex(std::string_view utf8_path,
                                    std::string& hex_out,
                                    FileChecksumError& error_out,
                                    const bool* cancelled = nullptr) {
    Sha256Result result = compute_file_sha256(utf8_path, cancelled);
    hex_out = result.ok ? result.hex : std::string();
    error_out = result.error;
    return result.ok;
}

// --- digest text helpers ---------------------------------------------------
// Python displays the digest as bare lowercase hex (hexdigest(),
// downloader.py:1166). Normalisation here is a superset of Python's
// `.lower()` compare (downloader.py:1167): whitespace and ':' byte
// separators are stripped and case folded, so certutil/PowerShell-style
// pasted hashes also verify.
inline std::string normalize_hex_digest(std::string_view value) {
    std::string out;
    out.reserve(value.size());
    for (char ch : value) {
        if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n' || ch == ':')
            continue;
        if (ch >= 'A' && ch <= 'F') ch = char(ch - 'A' + 'a');
        out.push_back(ch);
    }
    return out;
}

inline bool is_valid_sha256_hex(std::string_view normalized) {
    if (normalized.size() != kSha256HexLen) return false;
    for (char ch : normalized) {
        bool digit = ch >= '0' && ch <= '9';
        bool lower_hex = ch >= 'a' && ch <= 'f';
        if (!digit && !lower_hex) return false;
    }
    return true;
}

// Accepts a bare digest, a "xx:xx: ..." separated digest, or a full
// Python "<algorithm>:<hex>" result whose algorithm is sha256/sha-256.
inline std::string normalize_sha256_expected(std::string_view value,
                                             bool& valid_out) {
    std::string_view rest = value;
    size_t colon = value.find(':');
    if (colon != std::string_view::npos) {
        std::string token = lower_text(trim_text(value.substr(0, colon)));
        if (token == "sha256" || token == "sha-256")
            rest = value.substr(colon + 1);
    }
    std::string normalized = normalize_hex_digest(rest);
    valid_out = is_valid_sha256_hex(normalized);
    return normalized;
}

inline std::string to_upper_hex(std::string_view hex) {
    std::string out = lower_text(hex);
    for (char& ch : out)
        if (ch >= 'a' && ch <= 'f') ch = char(ch - 'a' + 'A');
    return out;
}

// Grouped display (e.g. 4-char groups separated by one space). Python
// never groups its display string; this is for integrator UI use only.
inline std::string format_grouped_hex(std::string_view hex, size_t group = 4,
                                      char separator = ' ') {
    std::string clean = normalize_hex_digest(hex);
    if (group == 0) return clean;
    std::string out;
    for (size_t i = 0; i < clean.size(); ++i) {
        if (i > 0 && i % group == 0) out.push_back(separator);
        out.push_back(clean[i]);
    }
    return out;
}

// downloader.py:1166 -- f"{algorithm}:{digest.hexdigest()}" (lowercased).
inline std::string format_checksum_result(std::string_view algorithm,
                                          std::string_view hex) {
    return lower_text(trim_text(algorithm)) + ":" +
           normalize_hex_digest(hex);
}

inline std::string format_sha256_result(std::string_view hex) {
    return format_checksum_result("sha256", hex);
}

// Splits a stored "<algorithm>:<hex>" result (downloader.py:1166). Without
// a colon the whole text is treated as the hex of an unnamed algorithm.
inline bool parse_checksum_result(std::string_view text,
                                  std::string& algorithm_out,
                                  std::string& hex_out) {
    algorithm_out.clear();
    hex_out.clear();
    size_t colon = text.find(':');
    if (colon == std::string_view::npos) {
        hex_out = normalize_hex_digest(text);
        return is_valid_sha256_hex(hex_out);
    }
    algorithm_out = lower_text(trim_text(text.substr(0, colon)));
    hex_out = normalize_hex_digest(text.substr(colon + 1));
    return !algorithm_out.empty() && !hex_out.empty();
}

// app/main.py:760 -- the popup's exact message text.
inline std::string checksum_verified_text(std::string_view checksum_result) {
    return "Verified: " + std::string(checksum_result);
}

inline std::wstring checksum_verified_text_wide(
        std::string_view checksum_result) {
    return utf8_to_wide(checksum_verified_text(checksum_result));
}

// --- verify ----------------------------------------------------------------

enum class VerifyResult { match, mismatch, error };

inline const char* verify_result_name(VerifyResult result) {
    switch (result) {
        case VerifyResult::match: return "match";
        case VerifyResult::mismatch: return "mismatch";
        case VerifyResult::error: return "error";
    }
    return "error";
}

struct VerifyOutcome {
    VerifyResult result = VerifyResult::error;
    FileChecksumError error = FileChecksumError::unreadable;
    std::string computed_hex;          // set whenever hashing succeeded
    std::string normalized_expected;   // set whenever expected normalised
};

// Constant-time-ish equality: always walks the longer input and accumu-
// lates differences, so a matched prefix leaks no timing shortcut.
inline bool constant_time_equal(std::string_view a, std::string_view b) {
    unsigned diff = a.size() == b.size() ? 0u : 1u;
    size_t n = a.size() > b.size() ? a.size() : b.size();
    for (size_t i = 0; i < n; ++i) {
        unsigned char ca = i < a.size() ? static_cast<unsigned char>(a[i])
                                        : static_cast<unsigned char>('0');
        unsigned char cb = i < b.size() ? static_cast<unsigned char>(b[i])
                                        : static_cast<unsigned char>('0');
        diff |= unsigned(ca ^ cb);
    }
    return diff == 0;
}

// Recompute the file's SHA-256 and compare against `expected` (bare hex,
// separated hex, or a "sha256:<hex>" Python result). An expected value
// that is not 64 hex chars after normalisation is error/invalid_expected,
// never a silent mismatch (mirrors downloader.py:1167-1168 failing hard).
inline VerifyOutcome verify_file_sha256(const std::wstring& path,
                                        std::string_view expected,
                                        const bool* cancelled = nullptr) {
    VerifyOutcome out;
    bool valid = false;
    out.normalized_expected = normalize_sha256_expected(expected, valid);
    if (!valid) {
        out.error = FileChecksumError::invalid_expected;
        return out;
    }
    Sha256Result hashed = compute_file_sha256(path, cancelled);
    if (!hashed.ok) {
        out.error = hashed.error;
        return out;
    }
    out.computed_hex = hashed.hex;
    out.error = FileChecksumError::ok;
    out.result = constant_time_equal(hashed.hex, out.normalized_expected)
                     ? VerifyResult::match
                     : VerifyResult::mismatch;
    return out;
}

inline VerifyOutcome verify_file_sha256(std::string_view utf8_path,
                                        std::string_view expected,
                                        const bool* cancelled = nullptr) {
    return verify_file_sha256(utf8_to_wide(utf8_path), expected, cancelled);
}

// Verify against a stored Python "<algorithm>:<hex>" result string. Only
// sha256/sha-256 results can be recomputed here; any other algorithm is
// error/invalid_expected (its Python-verified string may still be shown
// verbatim via checksum_verified_text()).
inline VerifyOutcome verify_checksum_result_file(
        const std::wstring& path, std::string_view checksum_result,
        const bool* cancelled = nullptr) {
    std::string algorithm, hex;
    if (!parse_checksum_result(checksum_result, algorithm, hex) ||
        (!algorithm.empty() && algorithm != "sha256" &&
         algorithm != "sha-256")) {
        VerifyOutcome out;
        out.error = FileChecksumError::invalid_expected;
        return out;
    }
    return verify_file_sha256(path, hex, cancelled);
}

// ---------------------------------------------------------------------------
// Completion-event glue: plain function-pointer hooks main.cpp can wire
// into its completion checker. Defaults play the configured sound, which
// is all Python does (main.py:2697-2699); a hook may intercept (e.g. to
// also show the popup) and return whether a sound started.
// ---------------------------------------------------------------------------

struct CompletionEventHooks {
    using Hook = bool (*)(const std::wstring& file_path,
                          const SoundSettings& sounds, void* user);
    Hook on_completed = nullptr;
    Hook on_error = nullptr;
    void* user = nullptr;
};

inline bool default_on_completed(const std::wstring& /*file_path*/,
                                 const SoundSettings& sounds, void* /*user*/) {
    return play_completed_sound(sounds);
}

inline bool default_on_error(const std::wstring& /*file_path*/,
                             const SoundSettings& sounds, void* /*user*/) {
    return play_error_sound(sounds);
}

inline CompletionEventHooks make_default_hooks(void* user = nullptr) {
    CompletionEventHooks hooks;
    hooks.on_completed = &default_on_completed;
    hooks.on_error = &default_on_error;
    hooks.user = user;
    return hooks;
}

// Dispatch one already-selected event. SoundEvent::none never calls a
// hook. A null hook falls back to the default (play the sound) behaviour.
inline bool dispatch_completion_event(const CompletionEventHooks& hooks,
                                      SoundEvent event,
                                      const std::wstring& file_path,
                                      const SoundSettings& sounds) {
    switch (event) {
        case SoundEvent::completed:
            return hooks.on_completed
                       ? hooks.on_completed(file_path, sounds, hooks.user)
                       : default_on_completed(file_path, sounds, hooks.user);
        case SoundEvent::error:
            return hooks.on_error
                     ? hooks.on_error(file_path, sounds, hooks.user)
                     : default_on_error(file_path, sounds, hooks.user);
        case SoundEvent::none:
            return false;
    }
    return false;
}

// Full app/main.py:2693-2700 step for one polled row: select the event
// from the previous->current transition, dispatch it, return the event.
inline SoundEvent handle_status_transition(
        const CompletionEventHooks& hooks,
        std::optional<std::wstring_view> previous, std::wstring_view current,
        const std::wstring& file_path, const SoundSettings& sounds) {
    SoundEvent event = event_for_transition(previous, current);
    dispatch_completion_event(hooks, event, file_path, sounds);
    return event;
}

inline SoundEvent handle_status_transition(
        const CompletionEventHooks& hooks,
        std::optional<std::string_view> previous, std::string_view current,
        const std::wstring& file_path, const SoundSettings& sounds) {
    SoundEvent event = event_for_transition(previous, current);
    dispatch_completion_event(hooks, event, file_path, sounds);
    return event;
}

}  // namespace sounds_checksum
