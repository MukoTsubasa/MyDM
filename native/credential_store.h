#pragma once

// URL-scoped site logins protected with Windows DPAPI (native port of
// core/credentials.py, consumed like core/downloader.py's _request).
//
// Python interop (verified against core/credentials.py):
//   * _crypt (core/credentials.py:21-43) calls CryptProtectData /
//     CryptUnprotectData with description=NULL, entropy=NULL,
//     reserved=NULL, prompt=NULL and FLAGS=0. There is no app entropy
//     string and no CRYPTPROTECT_UI_FORBIDDEN flag in Python, so this
//     header deliberately uses entropy=NULL and flags=0 too: any other
//     entropy would make Python blobs undecryptable here (and vice
//     versa). Do not "improve" this without migrating every blob.
//   * Plaintext fed to DPAPI is UTF-8 (core/credentials.py:48,58 via
//     text.encode("utf-8") / decode("utf-8", "replace")).
//   * An entry blob protects the combined string "user\npassword"
//     (make_blob, core/credentials.py:99-100); the blob is standard
//     base64 (encrypt, core/credentials.py:49) because on-disk entries
//     are {"url": ..., "user": ..., "blob": ...} (app/dialogs.py:317).
//   * Empty plaintext returns None in Python (core/credentials.py:22),
//     so protect_password("") is an `empty` error here; an empty
//     *password* still works through make_blob("user\n").
//
// Memory hygiene: DPAPI output buffers are LocalFree'd (after a
// SecureZeroMemory wipe of our copy) on every path, and every
// plaintext copy this header creates internally (DPAPI input buffer,
// the combined "user\npassword" / "user:password" strings, decrypted
// blob text) is SecureZeroMemory'd before release. std::string values
// RETURNED to the caller (unprotected passwords, header values) are
// the caller's responsibility to wipe and drop promptly; returning
// them by value is the documented seam, not a safe vault.
//
// Link requirements for a TU including this header:
//   crypt32.lib (-lcrypt32 for CryptProtectData/CryptUnprotectData)
//   -- already present in native/build.ps1 (wave 1/2).

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <dpapi.h>

#include <cctype>
#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "json.h"

namespace credential_store {

// Settings key suggested for the encoded entries blob. The legacy key
// "site_logins" (read today in native/main.cpp) holds url/user-only
// rows; decode_entries_blob parses that shape too, so the integrator
// can migrate readers onto this key without losing legacy rows.
inline constexpr const char* kSettingsKey = "site_logins_v1";

// JSON field names, exactly as on disk in Python (core/credentials.py
// entry.get("blob")/:74, app/dialogs.py:317): "url", "user", "blob".
inline constexpr const char* kFieldUrl = "url";
inline constexpr const char* kFieldUser = "user";
inline constexpr const char* kFieldBlob = "blob";

// One stored login. protected_blob_b64 is the base64 DPAPI blob of
// "user\npassword" (field name "blob" in JSON); empty for legacy
// url/user-only rows (e.g. rows written by python_migration.h, which
// deliberately drops Python blobs).
struct CredentialEntry {
    std::string url;
    std::string user;
    std::string protected_blob_b64;
    bool has_blob() const { return !protected_blob_b64.empty(); }
    bool operator==(const CredentialEntry& other) const {
        return url == other.url && user == other.user &&
               protected_blob_b64 == other.protected_blob_b64;
    }
};

// Display row for the Options dialog: url/user ONLY, never secrets.
struct PublicEntry {
    std::string url;
    std::string user;
    bool operator==(const PublicEntry& other) const {
        return url == other.url && user == other.user;
    }
};

// ---------------------------------------------------------------- errors --

enum class DpapiError {
    ok = 0,
    empty,                 // empty plaintext/blob (Python returns None)
    bad_base64,            // not valid standard base64
    dpapi_failed,          // CryptProtect/UnprotectData returned FALSE
    wrong_user_or_machine, // DPAPI key-state failure (other user/machine)
    missing_separator,     // decrypted blob has no "user\npassword" split
    invalid_input,         // e.g. empty URL passed to add
};

inline const char* dpapi_error_name(DpapiError error) {
    switch (error) {
        case DpapiError::ok: return "ok";
        case DpapiError::empty: return "empty";
        case DpapiError::bad_base64: return "bad_base64";
        case DpapiError::dpapi_failed: return "dpapi_failed";
        case DpapiError::wrong_user_or_machine:
            return "wrong_user_or_machine";
        case DpapiError::missing_separator: return "missing_separator";
        case DpapiError::invalid_input: return "invalid_input";
    }
    return "unknown";
}

struct DpapiResult {
    DpapiError error = DpapiError::dpapi_failed;
    std::string value;  // base64 (protect) or UTF-8 plaintext (unprotect)
    bool ok() const { return error == DpapiError::ok; }
};

struct BlobResult {
    DpapiError error = DpapiError::dpapi_failed;
    std::string user;      // from inside the blob (Python trusts this,
    std::string password;  // not entry.user -- see find_login)
    bool ok() const { return error == DpapiError::ok; }
};

// ---------------------------------------------------------------- base64 --
// Standard alphabet with '=' padding (Python base64.b64encode,
// core/credentials.py:49). Decoding is strict about characters and
// padding placement but tolerates missing padding (length % 4 == 2/3).

inline std::string base64_encode(const std::string& data) {
    static constexpr char kAlphabet[] =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve(((data.size() + 2) / 3) * 4);
    for (std::size_t i = 0; i < data.size(); i += 3) {
        std::uint32_t chunk = static_cast<unsigned char>(data[i]) << 16;
        std::size_t remaining = data.size() - i;
        if (remaining > 1)
            chunk |= static_cast<unsigned char>(data[i + 1]) << 8;
        if (remaining > 2)
            chunk |= static_cast<unsigned char>(data[i + 2]);
        out.push_back(kAlphabet[(chunk >> 18) & 63]);
        out.push_back(kAlphabet[(chunk >> 12) & 63]);
        out.push_back(remaining > 1 ? kAlphabet[(chunk >> 6) & 63] : '=');
        out.push_back(remaining > 2 ? kAlphabet[chunk & 63] : '=');
    }
    return out;
}

inline bool base64_decode(const std::string& text, std::string& out) {
    out.clear();
    if (text.size() % 4 == 1) return false;
    auto value_of = [](char ch) -> int {
        if (ch >= 'A' && ch <= 'Z') return ch - 'A';
        if (ch >= 'a' && ch <= 'z') return ch - 'a' + 26;
        if (ch >= '0' && ch <= '9') return ch - '0' + 52;
        if (ch == '+') return 62;
        if (ch == '/') return 63;
        return -1;
    };
    std::size_t padding = 0;
    while (padding < text.size() && text[text.size() - 1 - padding] == '=')
        ++padding;
    if (padding > 2) return false;
    const std::size_t body = text.size() - padding;
    if (padding > 0 && text.size() % 4 != 0) return false;
    for (std::size_t i = 0; i < body; ++i)
        if (value_of(text[i]) < 0) return false;  // also rejects '=' inside
    out.reserve((body * 6) / 8 + 3);
    std::uint32_t accumulator = 0;
    int bits = 0;
    for (std::size_t i = 0; i < body; ++i) {
        accumulator = (accumulator << 6) |
                      static_cast<std::uint32_t>(value_of(text[i]));
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out.push_back(char((accumulator >> bits) & 0xFF));
        }
    }
    if (padding == 1 && body % 4 != 3) return false;
    if (padding == 2 && body % 4 != 2) return false;
    if (padding == 0 && body % 4 == 1) return false;
    return true;
}

// ------------------------------------------------------------------ DPAPI --

namespace detail {

inline void secure_wipe(std::string& text) {
    if (!text.empty()) SecureZeroMemory(text.data(), text.size());
}

// Mirror of core/credentials.py _crypt: entropy NULL, flags 0.
// Failure mapping: NTE_BAD_KEY_STATE / CRYPT_E_REVOKED (blob protected
// for another user/machine, incl. a restored profile) become
// wrong_user_or_machine; everything else (tampered HMAC, truncated
// blob, ...) is dpapi_failed.
inline DpapiResult crypt_bytes(const std::string& data, bool protect) {
    DpapiResult result;
    if (data.empty()) {  // core/credentials.py:22 -> None
        result.error = DpapiError::empty;
        return result;
    }
    // DPAPI input copy; wiped after the call.
    std::string buffer = data;
    DATA_BLOB input{static_cast<DWORD>(buffer.size()),
                    reinterpret_cast<BYTE*>(buffer.data())};
    DATA_BLOB output{0, nullptr};
    const BOOL succeeded = protect
        ? CryptProtectData(&input, nullptr, nullptr, nullptr, nullptr, 0,
                           &output)
        : CryptUnprotectData(&input, nullptr, nullptr, nullptr, nullptr, 0,
                             &output);
    const DWORD saved_error = GetLastError();
    secure_wipe(buffer);
    if (!succeeded) {
        result.error = (saved_error == static_cast<DWORD>(0x8009000Bu) ||
                        saved_error == static_cast<DWORD>(0x8009200Au))
            ? DpapiError::wrong_user_or_machine
            : DpapiError::dpapi_failed;
        return result;
    }
    result.value.assign(reinterpret_cast<const char*>(output.pbData),
                        output.cbData);
    if (output.pbData && output.cbData > 0)
        SecureZeroMemory(output.pbData, output.cbData);
    if (output.pbData) LocalFree(output.pbData);
    result.error = DpapiError::ok;
    return result;
}

}  // namespace detail

// Protect one UTF-8 password string -> base64 blob (Python encrypt()).
inline DpapiResult protect_password(const std::string& password_utf8) {
    DpapiResult result;
    if (password_utf8.empty()) {
        result.error = DpapiError::empty;
        return result;
    }
    DpapiResult encrypted =
        detail::crypt_bytes(password_utf8, /*protect=*/true);
    if (!encrypted.ok()) {
        result.error = encrypted.error;
        return result;
    }
    result.value = base64_encode(encrypted.value);
    detail::secure_wipe(encrypted.value);
    result.error = DpapiError::ok;
    return result;
}

// Unprotect a base64 blob -> UTF-8 plaintext (Python decrypt()).
inline DpapiResult unprotect_password(const std::string& blob_b64) {
    DpapiResult result;
    if (blob_b64.empty()) {
        result.error = DpapiError::empty;
        return result;
    }
    std::string decoded;
    if (!base64_decode(blob_b64, decoded)) {
        result.error = DpapiError::bad_base64;
        return result;
    }
    if (decoded.empty()) {
        result.error = DpapiError::empty;
        return result;
    }
    DpapiResult plain = detail::crypt_bytes(decoded, /*protect=*/false);
    detail::secure_wipe(decoded);
    result.error = plain.error;
    result.value = std::move(plain.value);
    return result;
}

// Protect "user\npassword" -> base64 blob for CredentialEntry.
// Python make_blob (core/credentials.py:99-100) under its Python name.
inline DpapiResult protect_blob(const std::string& user,
                                const std::string& password) {
    std::string combined = user + "\n" + password;
    DpapiResult encrypted = protect_password(combined);
    detail::secure_wipe(combined);
    return encrypted;
}

inline DpapiResult make_blob(const std::string& user,
                             const std::string& password) {
    return protect_blob(user, password);
}

// Inverse of protect_blob / Python decrypt+split (credentials.py:88-91):
// split on the FIRST '\n'; the password may itself contain newlines.
inline BlobResult parse_blob(const std::string& blob_b64) {
    BlobResult result;
    DpapiResult plain = unprotect_password(blob_b64);
    if (!plain.ok()) {
        result.error = plain.error;
        return result;
    }
    const std::size_t split = plain.value.find('\n');
    if (split == std::string::npos) {
        detail::secure_wipe(plain.value);
        result.error = DpapiError::missing_separator;
        return result;
    }
    result.user = plain.value.substr(0, split);
    result.password = plain.value.substr(split + 1);
    detail::secure_wipe(plain.value);
    result.error = DpapiError::ok;
    return result;
}

// ------------------------------------------------------------- URL parse --
// Minimal mirror of the urllib.parse.urlsplit behaviour find_login
// relies on (core/credentials.py:64-85): scheme and hostname compared
// case-insensitively, .port compared as Optional[int] (an explicit
// default port does NOT equal an absent one), path compared raw
// (no percent-decoding, no normalisation).

namespace detail {

struct ParsedUrl {
    bool valid = false;
    bool port_valid = true;
    std::string scheme;  // lowercased
    std::string host;    // lowercased, brackets/userinfo stripped
    std::optional<long> port;
    std::string path;  // "" when absent (callers default it to "/")
};

inline std::string lower_ascii(std::string text) {
    for (char& ch : text)
        ch = char(std::tolower(static_cast<unsigned char>(ch)));
    return text;
}

inline ParsedUrl parse_url(const std::string& url) {
    ParsedUrl out;
    const std::size_t scheme_end = url.find("://");
    if (scheme_end == std::string::npos || scheme_end == 0) return out;
    for (std::size_t i = 0; i < scheme_end; ++i) {
        const char ch = url[i];
        const bool ok = std::isalnum(static_cast<unsigned char>(ch)) ||
                        ch == '+' || ch == '-' || ch == '.';
        if (!ok || (i == 0 && !std::isalpha(static_cast<unsigned char>(ch))))
            return out;
    }
    out.scheme = lower_ascii(url.substr(0, scheme_end));
    const std::size_t authority_begin = scheme_end + 3;
    std::size_t authority_end = url.find_first_of("/?#", authority_begin);
    if (authority_end == std::string::npos) authority_end = url.size();
    std::string authority = url.substr(authority_begin,
                                       authority_end - authority_begin);
    if (const std::size_t at = authority.rfind('@'); at != std::string::npos)
        authority = authority.substr(at + 1);
    std::string host;
    std::string port_text;
    bool has_port = false;
    if (!authority.empty() && authority.front() == '[') {
        const std::size_t close = authority.find(']');
        if (close == std::string::npos) return out;
        host = authority.substr(0, close + 1);
        if (close + 1 < authority.size()) {
            if (authority[close + 1] != ':') return out;
            has_port = true;
            port_text = authority.substr(close + 2);
        }
    } else if (const std::size_t colon = authority.rfind(':');
               colon != std::string::npos) {
        host = authority.substr(0, colon);
        has_port = true;
        port_text = authority.substr(colon + 1);
    } else {
        host = authority;
    }
    if (host.empty()) return out;
    out.host = lower_ascii(host);
    if (has_port && !port_text.empty()) {
        long value = 0;
        for (const char ch : port_text) {
            if (!std::isdigit(static_cast<unsigned char>(ch))) {
                out.port_valid = false;  // urlsplit .port raises ValueError
                return out;
            }
            value = value * 10 + (ch - '0');
            if (value > 65535) {
                out.port_valid = false;
                return out;
            }
        }
        out.port = value;
    }
    // has_port with empty port text: urlsplit .port is None. Matches.
    if (authority_end < url.size() && url[authority_end] == '/') {
        std::size_t path_end = url.find_first_of("?#", authority_end);
        if (path_end == std::string::npos) path_end = url.size();
        out.path = url.substr(authority_end, path_end - authority_end);
    }
    out.valid = true;
    return out;
}

inline bool url_identity_equal(const ParsedUrl& a, const ParsedUrl& b) {
    return a.valid && b.valid && a.port_valid && b.port_valid &&
           a.scheme == b.scheme && a.host == b.host && a.port == b.port &&
           (a.path.empty() ? "/" : a.path) == (b.path.empty() ? "/" : b.path);
}

// Identity used by add/remove (NOT the prefix rule of find_login):
// byte-identical URLs always match; otherwise scheme/host lowercased,
// port-optional equal and path byte-equal (Python's parsed parts).
inline bool same_stored_url(const std::string& a, const std::string& b) {
    if (a == b) return true;
    return url_identity_equal(parse_url(a), parse_url(b));
}

inline std::string trim_spaces(const std::string& text) {
    const std::size_t begin = text.find_first_not_of(" \t\r\n");
    if (begin == std::string::npos) return "";
    const std::size_t end = text.find_last_not_of(" \t\r\n");
    return text.substr(begin, end - begin + 1);
}

}  // namespace detail

// ------------------------------------------------------------------- JSON --

enum class ParseError {
    ok = 0,
    malformed_json,
    not_array,
    entry_not_object,
    missing_url,       // "url" absent, empty, or whitespace-only
    wrong_field_type,  // url/user/blob/username present but not a string
};

inline const char* parse_error_name(ParseError error) {
    switch (error) {
        case ParseError::ok: return "ok";
        case ParseError::malformed_json: return "malformed_json";
        case ParseError::not_array: return "not_array";
        case ParseError::entry_not_object: return "entry_not_object";
        case ParseError::missing_url: return "missing_url";
        case ParseError::wrong_field_type: return "wrong_field_type";
    }
    return "unknown";
}

struct ParseResult {
    ParseError error = ParseError::malformed_json;
    std::size_t entry_index = 0;  // valid when error != ok/not_array/...
    std::vector<CredentialEntry> entries;  // empty unless error == ok
    bool ok() const { return error == ParseError::ok; }
};

// Serialize exactly like Python dicts built in app/dialogs.py:317:
// {"url":...,"user":...,"blob":...} with "blob" omitted for legacy
// blob-less rows. Unknown Python-side extra fields are not preserved
// (nothing in Python reads them back).
inline std::string serialize_entries_json(
        const std::vector<CredentialEntry>& entries) {
    std::string out = "[";
    bool first = true;
    for (const CredentialEntry& entry : entries) {
        if (!first) out += ",";
        first = false;
        out += "{\"url\":" + json_quote(entry.url) +
               ",\"user\":" + json_quote(entry.user);
        if (entry.has_blob())
            out += ",\"blob\":" + json_quote(entry.protected_blob_b64);
        out += "}";
    }
    return out + "]";
}

// url/user-only serialization for display paths (guaranteed secret-free).
inline std::string serialize_public_json(
        const std::vector<CredentialEntry>& entries) {
    std::string out = "[";
    bool first = true;
    for (const CredentialEntry& entry : entries) {
        if (!first) out += ",";
        first = false;
        out += "{\"url\":" + json_quote(entry.url) +
               ",\"user\":" + json_quote(entry.user) + "}";
    }
    return out + "]";
}

// Parse a site_logins JSON array. Tolerates legacy url/user-only rows
// (missing "blob" -> empty protected_blob_b64) and the "username"
// alias native/main.cpp already honours. Rejects (typed) malformed
// JSON, non-arrays, non-object entries, entries without a URL, and
// known fields of the wrong JSON type. Unknown fields are ignored.
inline ParseResult parse_entries_json(const std::string& text) {
    ParseResult result;
    Json parsed;
    if (!JsonParser(text).parse(parsed)) {
        result.error = ParseError::malformed_json;
        return result;
    }
    if (parsed.type != Json::Type::array) {
        result.error = ParseError::not_array;
        return result;
    }
    std::vector<CredentialEntry> entries;
    for (std::size_t i = 0; i < parsed.items.size(); ++i) {
        const Json& item = parsed.items[i];
        result.entry_index = i;
        if (item.type != Json::Type::object) {
            result.error = ParseError::entry_not_object;
            return result;
        }
        auto string_field = [&](const char* key, bool required,
                                std::string& value) -> bool {
            const Json* field = item.get(key);
            if (!field) {
                value.clear();
                return !required;
            }
            if (field->type != Json::Type::string) return false;
            value = field->text;
            return true;
        };
        CredentialEntry entry;
        if (!string_field(kFieldUrl, false, entry.url) ||
            !string_field(kFieldUser, false, entry.user) ||
            !string_field(kFieldBlob, false, entry.protected_blob_b64)) {
            result.error = ParseError::wrong_field_type;
            return result;
        }
        if (entry.user.empty()) {
            std::string alias;
            if (!string_field("username", false, alias)) {
                result.error = ParseError::wrong_field_type;
                return result;
            }
            entry.user = alias;
        }
        if (detail::trim_spaces(entry.url).empty()) {
            result.error = ParseError::missing_url;
            return result;
        }
        entries.push_back(std::move(entry));
    }
    result.entries = std::move(entries);
    result.error = ParseError::ok;
    return result;
}

// ------------------------------------------------------- settings blob --
// encode_entries_blob output contains only url/user/base64-DPAPI-blob:
// a plaintext password substring cannot appear (DPAPI ciphertext is
// base64 of encrypted bytes; see tests). Empty text decodes as an
// absent setting (empty list) rather than malformed JSON.
inline std::string encode_entries_blob(
        const std::vector<CredentialEntry>& entries) {
    return serialize_entries_json(entries);
}

inline ParseResult decode_entries_blob(const std::string& text) {
    if (detail::trim_spaces(text).empty()) {
        ParseResult result;
        result.error = ParseError::ok;
        return result;
    }
    return parse_entries_json(text);
}

// ------------------------------------------------------------- store ops --

inline std::vector<PublicEntry> list_public(
        const std::vector<CredentialEntry>& entries) {
    std::vector<PublicEntry> out;
    out.reserve(entries.size());
    for (const CredentialEntry& entry : entries)
        out.push_back({entry.url, entry.user});  // never blob/password
    return out;
}

enum class AddResult {
    added = 0,
    replaced,       // same stored-URL identity + same user existed
    invalid_url,    // empty/whitespace-only URL
    protect_failed, // DPAPI failed; entries unchanged
};

// Insert or replace. Python's dialog APPENDS unconditionally
// (app/dialogs.py:317), which leaves later duplicates unreachable
// because find_login keeps the FIRST entry on a path-length tie
// (core/credentials.py:94). Native deviates deliberately: re-adding
// the same URL+user updates its password instead of stacking a dead
// duplicate. URL identity for replacement follows Python's parsed
// parts (scheme/host case-insensitive, port-optional equal, path
// byte-equal -- see detail::same_stored_url); user compares exactly
// (Basic-auth user names are case-sensitive).
inline AddResult upsert_entry(std::vector<CredentialEntry>& entries,
                              const CredentialEntry& entry) {
    if (detail::trim_spaces(entry.url).empty())
        return AddResult::invalid_url;
    for (CredentialEntry& existing : entries) {
        if (existing.user == entry.user &&
            detail::same_stored_url(existing.url, entry.url)) {
            existing = entry;
            return AddResult::replaced;
        }
    }
    entries.push_back(entry);
    return AddResult::added;
}

// Protect (user,password) and upsert. On DPAPI failure the list is
// untouched and *protect_error (if given) holds the typed error.
inline AddResult add_login(std::vector<CredentialEntry>& entries,
                           const std::string& url, const std::string& user,
                           const std::string& password,
                           DpapiError* protect_error = nullptr) {
    if (detail::trim_spaces(url).empty()) {
        if (protect_error) *protect_error = DpapiError::invalid_input;
        return AddResult::invalid_url;
    }
    DpapiResult blob = protect_blob(user, password);
    if (!blob.ok()) {
        if (protect_error) *protect_error = blob.error;
        return AddResult::protect_failed;
    }
    CredentialEntry entry{url, user, blob.value};
    detail::secure_wipe(blob.value);
    return upsert_entry(entries, entry);
}

// Remove every entry stored at `url` (exact/parsed identity, see
// same_stored_url); the overload also requires an exact user match.
// Python's _remove_login (app/dialogs.py:320-325) removes by dialog
// index -- remove_entry_at below is that mirror.
inline std::size_t remove_entries(std::vector<CredentialEntry>& entries,
                                  const std::string& url) {
    std::size_t removed = 0;
    for (auto it = entries.begin(); it != entries.end();) {
        if (detail::same_stored_url(it->url, url)) {
            it = entries.erase(it);
            ++removed;
        } else {
            ++it;
        }
    }
    return removed;
}

inline std::size_t remove_entries(std::vector<CredentialEntry>& entries,
                                  const std::string& url,
                                  const std::string& user) {
    std::size_t removed = 0;
    for (auto it = entries.begin(); it != entries.end();) {
        if (it->user == user && detail::same_stored_url(it->url, url)) {
            it = entries.erase(it);
            ++removed;
        } else {
            ++it;
        }
    }
    return removed;
}

inline bool remove_entry_at(std::vector<CredentialEntry>& entries,
                            std::size_t index) {
    if (index >= entries.size()) return false;
    entries.erase(entries.begin() + static_cast<std::ptrdiff_t>(index));
    return true;
}

// ------------------------------------------------------------------ find --

struct FoundLogin {
    std::string user;      // user from INSIDE the blob (Python trusts
    std::string password;  // it over entry.user -- credentials.py:88-95)
    std::size_t entry_index = 0;
};

// Mirror of find_login (core/credentials.py:61-96): scheme/host
// case-insensitive equality, port-optional equality, saved path is a
// prefix on a '/' boundary of the request path, longest saved path
// wins (ties keep the first). Blob-less, undecryptable, separator-less
// and empty-blob-user entries are skipped exactly as in Python.
inline std::optional<FoundLogin> find_login(
        const std::vector<CredentialEntry>& entries,
        const std::string& url) {
    const detail::ParsedUrl target = detail::parse_url(url);
    if (!target.valid || !target.port_valid) return std::nullopt;
    const std::string target_path = target.path.empty() ? "/" : target.path;
    std::optional<FoundLogin> best;
    std::size_t best_path_length = 0;
    for (std::size_t i = 0; i < entries.size(); ++i) {
        const CredentialEntry& entry = entries[i];
        if (!entry.has_blob()) continue;  // decrypt("") -> None in Python
        const detail::ParsedUrl saved = detail::parse_url(entry.url);
        if (!saved.valid || !saved.port_valid) continue;
        if (saved.scheme != target.scheme || saved.host != target.host ||
            saved.port != target.port)
            continue;
        const std::string saved_path = saved.path.empty() ? "/" : saved.path;
        std::string prefix = saved_path;
        while (!prefix.empty() && prefix.back() == '/') prefix.pop_back();
        prefix += "/";
        if (!(target_path == saved_path ||
              target_path.rfind(prefix, 0) == 0))
            continue;
        BlobResult blob = parse_blob(entry.protected_blob_b64);
        if (!blob.ok() || blob.user.empty()) continue;
        if (!best || saved_path.size() > best_path_length) {
            best_path_length = saved_path.size();
            best = FoundLogin{blob.user, blob.password, i};
        }
        detail::secure_wipe(blob.password);
        detail::secure_wipe(blob.user);
    }
    return best;
}

// Callback form: invokes cb(user, password) for the best login and
// returns whether one existed. The FoundLogin copies are wiped after
// cb returns; anything cb copies out is cb's responsibility.
template <typename Callback>
bool find_login_with_callback(const std::vector<CredentialEntry>& entries,
                              const std::string& url, Callback&& cb) {
    std::optional<FoundLogin> found = find_login(entries, url);
    if (!found) return false;
    cb(found->user, found->password);
    detail::secure_wipe(found->password);
    detail::secure_wipe(found->user);
    return true;
}

// -------------------------------------------------------------- headers --

// "Basic <base64(user:password)>" exactly as core/downloader.py:311-313
// builds it (UTF-8). This is the ONLY credential material this header
// ever hands to a request path, as a returned value for the caller.
inline std::string make_basic_authorization_header(
        const std::string& user, const std::string& password) {
    std::string combined = user + ":" + password;
    std::string token = base64_encode(combined);
    detail::secure_wipe(combined);
    return "Basic " + token;
}

// If no Authorization header exists yet (case-insensitive key check,
// core/downloader.py:308) and a login matches `url`, injects
// headers["Authorization"] and returns true; otherwise leaves the map
// untouched and returns false. Callers replay the map as before.
inline bool apply_to_headers(const std::vector<CredentialEntry>& entries,
                             const std::string& url,
                             std::map<std::string, std::string>& headers) {
    for (const auto& header : headers) {
        if (detail::lower_ascii(header.first) == "authorization")
            return false;
    }
    std::optional<FoundLogin> found = find_login(entries, url);
    if (!found) return false;
    headers["Authorization"] =
        make_basic_authorization_header(found->user, found->password);
    detail::secure_wipe(found->password);
    detail::secure_wipe(found->user);
    return true;
}

}  // namespace credential_store
