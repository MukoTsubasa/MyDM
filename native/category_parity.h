#pragma once

// Python-dict -> native-array category migration, plus native-array
// normalization. Pure JSON/text policy: no file I/O, no registry, no Win32.
//
// Live Python shape (the source of truth this converter mirrors):
//  * app/config_store.py DEFAULTS["categories"] = {} (line 51) and validate()
//    repairs a non-dict categories value to {} (lines 123-125); entries are
//    NOT deeply validated there, so hand-edited values may be malformed.
//  * app/main.py App._apply_categories (lines 1191-1221) rebuilds routing
//    rules: it starts from core/categories.py DEFAULT_RULES, renames the
//    "Archives" default to "Compressed", overlays each default's entry from
//    config["categories"] by exact (case-sensitive) name, then appends
//    every remaining dict entry as an extra rule. Folder goes through the
//    nested safe_folder(folder, fallback): str(folder or fallback) joined
//    under the download base must stay inside it (os.path.commonpath),
//    otherwise the fallback wins (the default folder for a default rule,
//    the category name for an extra rule).
//  * app/dialogs.py CategoryDialog._ok (lines 1579-1582) writes exactly
//    {"name", "extensions", "folder"} strings per category; manage_categories
//    (app/main.py:3708-3718) stores that dict under config["categories"].
//  * core/categories.py CategoryRouter._matches (lines 53-80) additionally
//    understands "mime", "domains", "min_size" and "max_size" criteria on a
//    rule, and route() substitutes "{category}" in the folder with the rule
//    name. Note _apply_categories itself only forwards folder/extensions
//    (plus the defaults' own fields); this converter additionally preserves
//    domains/mime/size criteria when a hand-edited dict carries them, which
//    is a deliberate, documented superset of _apply_categories.
//
// Native shape (what native/main.cpp category_folder reads from
// native_settings.categories): a JSON array of objects with string keys
// "name", "folder", "extensions", "domains", "mime" and integer keys
// "min_size"/"max_size". A supplied array REPLACES the native hardcoded
// defaults entirely (main.cpp returns "" after scanning a supplied list),
// and route_output rejects any ".." segment in a relative folder.
//
// Semantics encoded here:
//  * "{}" (and "") convert to the six _apply_categories default rules
//    (Archives renamed Compressed), NOT to "[]" -- "[]" would suppress
//    routing in the native router, while Python's {} keeps defaults live.
//  * Default rules come first in DEFAULT_RULES order, then extra entries
//    in document order (JSON object key order is recovered from the raw
//    text because the shared Json parser stores fields in a sorted map).
//    The "Archives" dict key is handled exactly as _apply_categories does:
//    it does not override the Compressed default; it becomes an extra rule
//    after the defaults (downstream folder mapping renames it anyway).
//  * Present-but-empty "extensions" on a default disables that default's
//    extension routing (Python data.get(key, default) semantics); a rule
//    left with no criteria at all is dropped by normalization with an issue.
//  * Folder sanitization follows ui_parity::folder_is_unsafe (absolute
//    drive/UNC/leading-separator or any ".." segment -> fallback). This is
//    stricter than Python safe_folder for a folder like "Sub/../Video"
//    (legal in Python, rejected here and by main.cpp route_output).
//  * Input aliases accepted for hand-edited dicts: "hosts" for "domains";
//    string-or-array-of-strings for extensions/domains/mime; integer or
//    decimal-string for min_size/max_size. Anything else on a known field
//    is dropped with an issue; unknown keys are ignored (as in Python).
//  * All output passes through ui_parity::validate_categories_json, then
//    size clamping (non-positive bounds dropped), case-insensitive
//    extension dedupe, min>max rule drop, and empty-rule drop. Issues use
//    ui_parity OptionIssue codes so callers can surface them uniformly.
//
// Integration (not performed here): at native settings load, read the
// stored categories text; if it parses as a JSON object, run
// convert_python_categories and store the resulting array text; if it is
// already an array, run normalize_native_categories. On conversion failure
// (ok=false) keep native defaults instead of storing anything.

#include "ui_parity.h"

#include <algorithm>
#include <cstdint>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace category_parity {

struct CategoryConversion {
    bool ok = false;
    std::string json; // native JSON array text when ok ("" for "" input)
    std::vector<ui_parity::NormalizedCategory> categories;
    std::vector<ui_parity::OptionIssue> issues;
};

namespace detail {

struct PythonDefaultRule {
    const char* name;
    const char* folder;
    const char* extensions;
};
// core/categories.py DEFAULT_RULES with the _apply_categories rename
// (Archives -> Compressed) already applied to the rule name.
inline const PythonDefaultRule* python_default_rules(std::size_t& count) {
    static const PythonDefaultRule rules[] = {
        {"Video", "Video",
         "mp4 mkv webm avi mov flv wmv m4v ts m3u8 mpd"},
        {"Music", "Music", "mp3 flac wav ogg m4a aac opus"},
        {"Compressed", "Compressed", "zip rar 7z tar gz bz2 xz zst iso"},
        {"Programs", "Programs", "exe msi apk deb rpm dmg appimage"},
        {"Documents", "Documents",
         "pdf doc docx xls xlsx ppt pptx csv txt odt rtf epub"},
        {"Images", "Images", "jpg jpeg png gif webp bmp svg tiff"},
    };
    count = sizeof(rules) / sizeof(rules[0]);
    return rules;
}

inline void add_issue(std::vector<ui_parity::OptionIssue>& issues,
                      ui_parity::OptionIssueCode code, bool is_error,
                      const std::string& message) {
    issues.push_back({"categories", code, is_error, message});
}

// Python safe_folder fallback, adapted to the pure model: no base directory
// is known here, so "inside the base" is decided by ui_parity's lexical
// unsafe-folder test (absolute or ".." segment).
inline std::string sanitize_folder(const std::string& raw,
                                   const std::string& fallback,
                                   const std::string& category_name,
                                   std::vector<ui_parity::OptionIssue>& issues) {
    std::string folder = ui_parity::trim(raw);
    if (folder.empty()) return fallback;
    if (ui_parity::has_control(folder) || ui_parity::folder_is_unsafe(folder)) {
        add_issue(issues, ui_parity::OptionIssueCode::category_folder_unsafe,
                  false,
                  "category '" + category_name +
                      "' folder escapes the download base; replaced with '" +
                      fallback + "'");
        return fallback;
    }
    return folder;
}

// extensions/domains/mime in a Python dict entry: a string, or (for
// hand-edited dicts) an array of strings joined with spaces.
inline bool space_string_field(const Json* value, std::string& out) {
    if (!value) return true;
    if (value->type == Json::Type::string) {
        out = value->text;
        return true;
    }
    if (value->type == Json::Type::array) {
        out.clear();
        for (const Json& item : value->items) {
            if (item.type != Json::Type::string) return false;
            if (!out.empty()) out += ' ';
            out += item.text;
        }
        return true;
    }
    return false;
}

inline bool parse_size_field(const Json* value, std::int64_t& out) {
    if (!value) return false;
    std::string text;
    if (value->type == Json::Type::number) {
        if (value->text.find_first_of(".eE") != std::string::npos) return false;
        text = value->text;
    } else if (value->type == Json::Type::string) {
        text = ui_parity::trim(value->text);
        if (text.empty()) return false;
    } else {
        return false;
    }
    try {
        std::size_t used = 0;
        long long parsed = std::stoll(text, &used, 10);
        if (used != text.size()) return false;
        out = static_cast<std::int64_t>(parsed);
        return true;
    } catch (...) {
        return false;
    }
}

// Key order of a JSON object as written. The shared Json parser keeps
// fields in a sorted map, which would lose Python's insertion order (the
// order _apply_categories appends extra rules, i.e. routing precedence).
// Only used on text that already parsed successfully.
inline std::vector<std::string> top_level_key_order(const std::string& text) {
    std::vector<std::string> keys;
    int depth = 0;
    bool in_string = false;
    std::size_t string_start = 0;
    for (std::size_t i = 0; i < text.size(); ++i) {
        const char c = text[i];
        if (in_string) {
            if (c == '\\') {
                ++i; // the escaped char cannot close the string
            } else if (c == '"') {
                in_string = false;
                if (depth == 1) {
                    std::size_t next = text.find_first_not_of(" \t\r\n", i + 1);
                    if (next != std::string::npos && text[next] == ':') {
                        std::string token =
                            text.substr(string_start, i + 1 - string_start);
                        Json parsed;
                        if (JsonParser(token).parse(parsed) &&
                            parsed.type == Json::Type::string)
                            keys.push_back(parsed.text);
                    }
                }
            }
            continue;
        }
        if (c == '"') {
            in_string = true;
            string_start = i;
        } else if (c == '{' || c == '[') {
            ++depth;
        } else if (c == '}' || c == ']') {
            --depth;
        }
    }
    return keys;
}

inline std::string categories_to_json(
    const std::vector<ui_parity::NormalizedCategory>& categories) {
    std::string out = "[";
    for (std::size_t i = 0; i < categories.size(); ++i) {
        if (i) out += ',';
        out += ui_parity::category_json_text(categories[i]);
    }
    return out + "]";
}

// One Python dict entry -> one intermediate native rule. `entry` may be
// null (absent); `is_default` selects the _apply_categories fallbacks.
inline ui_parity::NormalizedCategory build_rule(
    const std::string& name, const Json* entry, bool is_default,
    const std::string& default_folder, const std::string& default_extensions,
    std::vector<ui_parity::OptionIssue>& issues) {
    ui_parity::NormalizedCategory rule;
    rule.name = name;
    const std::string folder_fallback = is_default ? default_folder : name;
    rule.folder = folder_fallback;
    rule.extensions = is_default ? default_extensions : "";
    if (!entry) return rule;

    if (const Json* folder = entry->get("folder")) {
        if (folder->type == Json::Type::string) {
            rule.folder =
                sanitize_folder(folder->text, folder_fallback, name, issues);
        } else {
            add_issue(issues,
                      ui_parity::OptionIssueCode::category_entry_dropped,
                      false,
                      "category '" + name +
                          "' folder is not a string; fallback folder used");
        }
    }
    auto criteria_field = [&](const char* key, const char* alias,
                              std::string& dst, const std::string& fallback) {
        const Json* value = entry->get(key);
        const char* used_key = key;
        if (!value && alias) {
            value = entry->get(alias);
            used_key = alias;
        }
        if (!value) {
            dst = fallback;
            return;
        }
        std::string joined;
        if (!space_string_field(value, joined)) {
            add_issue(issues,
                      ui_parity::OptionIssueCode::category_entry_dropped,
                      false,
                      "category '" + name + "' field '" + used_key +
                          "' is not a string or string array; field ignored");
            dst = fallback;
            return;
        }
        dst = joined;
    };
    criteria_field("extensions", nullptr, rule.extensions,
                   is_default ? default_extensions : "");
    std::string domains_fallback;
    criteria_field("domains", "hosts", rule.domains, domains_fallback);
    criteria_field("mime", nullptr, rule.mime, "");
    auto size_field = [&](const char* key,
                          std::optional<std::int64_t>& dst) {
        const Json* value = entry->get(key);
        if (!value) return;
        std::int64_t parsed = 0;
        if (!parse_size_field(value, parsed)) {
            add_issue(issues,
                      ui_parity::OptionIssueCode::category_entry_dropped,
                      false,
                      "category '" + name + "' has a non-integer " + key +
                          "; field ignored");
            return;
        }
        dst = parsed;
    };
    size_field("min_size", rule.min_size);
    size_field("max_size", rule.max_size);
    return rule;
}

} // namespace detail

// Post-validation normalization shared by both entry points: dedupe
// extension tokens (case-insensitive; ui_parity already lowercase-strips
// them, so exact dedupe after its pass), drop non-positive size bounds
// (a bound <= 0 disables the bound in the native router, so emitting it
// would only add noise), drop inverted-range and criteria-free rules.
inline void normalize_category_list(
    std::vector<ui_parity::NormalizedCategory>& categories,
    std::vector<ui_parity::OptionIssue>& issues) {
    std::vector<ui_parity::NormalizedCategory> kept;
    for (ui_parity::NormalizedCategory& rule : categories) {
        std::vector<std::string> tokens;
        std::set<std::string> seen;
        for (const std::string& token :
             ui_parity::split_tokens(rule.extensions)) {
            std::string normalized = token;
            if (!normalized.empty() && normalized.front() == '.')
                normalized.erase(0, 1);
            normalized = ui_parity::lower_ascii(normalized);
            if (!normalized.empty() && seen.insert(normalized).second)
                tokens.push_back(normalized);
        }
        rule.extensions.clear();
        for (std::size_t i = 0; i < tokens.size(); ++i) {
            if (i) rule.extensions += ' ';
            rule.extensions += tokens[i];
        }
        rule.domains = ui_parity::trim(rule.domains);
        rule.mime = ui_parity::trim(rule.mime);
        if (rule.min_size && *rule.min_size <= 0) {
            detail::add_issue(
                issues, ui_parity::OptionIssueCode::value_clamped, false,
                "category '" + rule.name +
                    "' min_size <= 0 dropped (bound disabled)");
            rule.min_size.reset();
        }
        if (rule.max_size && *rule.max_size <= 0) {
            detail::add_issue(
                issues, ui_parity::OptionIssueCode::value_clamped, false,
                "category '" + rule.name +
                    "' max_size <= 0 dropped (bound disabled)");
            rule.max_size.reset();
        }
        if (rule.min_size && rule.max_size && *rule.min_size > *rule.max_size) {
            detail::add_issue(
                issues, ui_parity::OptionIssueCode::category_entry_dropped,
                false,
                "category '" + rule.name +
                    "' min_size exceeds max_size; rule dropped");
            continue;
        }
        const bool has_criteria =
            !rule.extensions.empty() || !rule.domains.empty() ||
            !rule.mime.empty() ||
            (rule.min_size && *rule.min_size > 0) ||
            (rule.max_size && *rule.max_size > 0);
        if (!has_criteria) {
            detail::add_issue(
                issues, ui_parity::OptionIssueCode::category_no_criteria,
                false,
                "category '" + rule.name +
                    "' has no routing criteria; empty rule dropped");
            continue;
        }
        kept.push_back(std::move(rule));
    }
    categories = std::move(kept);
}

// Validate + normalize a native JSON array (the shape
// ui_parity::validate_categories_json accepts). Empty text stays empty
// (native hardcoded defaults); a non-empty array normalizes to rebuilt
// array text, which is "[]" if every rule was dropped.
inline CategoryConversion normalize_native_categories(
    const std::string& json_text) {
    CategoryConversion result;
    const bool empty_input = ui_parity::trim(json_text).empty();
    std::string normalized_json;
    if (!ui_parity::validate_categories_json(json_text, result.categories,
                                             normalized_json, result.issues)) {
        result.categories.clear();
        result.json.clear();
        return result;
    }
    normalize_category_list(result.categories, result.issues);
    result.json = empty_input ? std::string()
                              : detail::categories_to_json(result.categories);
    result.ok = true;
    return result;
}

// Convert Python config categories (the dict shape persisted by
// app/config_store.py / written by CategoryDialog) to the native JSON
// array shape, mirroring app/main.py _apply_categories. An input that is
// already a native array is normalized and passed through with an issue
// noting that no dict conversion was needed.
inline CategoryConversion convert_python_categories(
    const std::string& json_text) {
    CategoryConversion result;
    const std::string trimmed = ui_parity::trim(json_text);
    Json root;
    if (trimmed.empty()) {
        root.type = Json::Type::object; // Python DEFAULTS categories == {}
    } else if (!JsonParser(json_text).parse(root)) {
        detail::add_issue(
            result.issues,
            ui_parity::OptionIssueCode::invalid_categories_json, true,
            "categories is not valid JSON; conversion failed");
        return result;
    }
    if (root.type == Json::Type::array) {
        CategoryConversion converted = normalize_native_categories(json_text);
        converted.issues.insert(
            converted.issues.begin(),
            {"categories",
             ui_parity::OptionIssueCode::category_entry_dropped, false,
             "input already uses the native array shape; "
             "normalized without dict conversion"});
        return converted;
    }
    if (root.type != Json::Type::object) {
        detail::add_issue(result.issues,
                          ui_parity::OptionIssueCode::invalid_categories_json,
                          true,
                          "categories must be a JSON object "
                          "({name:{folder,extensions}}) or array");
        return result;
    }

    std::vector<ui_parity::OptionIssue> issues;
    std::vector<ui_parity::NormalizedCategory> intermediate;
    std::size_t default_count = 0;
    const detail::PythonDefaultRule* defaults =
        detail::python_default_rules(default_count);
    std::set<std::string> default_names;
    for (std::size_t i = 0; i < default_count; ++i) {
        const detail::PythonDefaultRule& def = defaults[i];
        default_names.insert(def.name);
        const Json* entry = root.get(def.name);
        if (entry && entry->type != Json::Type::object) {
            detail::add_issue(
                issues, ui_parity::OptionIssueCode::category_entry_dropped,
                false,
                "category '" + std::string(def.name) +
                    "' is not an object; Python defaults kept");
            entry = nullptr;
        }
        intermediate.push_back(detail::build_rule(
            def.name, entry, true, def.folder, def.extensions, issues));
    }

    std::vector<std::string> order =
        trimmed.empty() ? std::vector<std::string>()
                        : detail::top_level_key_order(json_text);
    if (order.empty() && !trimmed.empty()) {
        // Defensive: fall back to the parser's (sorted) field order.
        for (const auto& field : root.fields) order.push_back(field.first);
    }
    for (const std::string& key : order) {
        if (default_names.count(key)) continue; // consumed above, exactly
        const Json* entry = root.get(key.c_str());
        if (!entry) continue;
        const std::string name = ui_parity::trim(key);
        if (name.empty() || ui_parity::has_control(name)) {
            detail::add_issue(
                issues, ui_parity::OptionIssueCode::category_entry_dropped,
                false, "category without a usable name; skipped");
            continue;
        }
        if (entry->type != Json::Type::object) {
            detail::add_issue(issues,
                              ui_parity::OptionIssueCode::category_entry_dropped,
                              false,
                              "category '" + name +
                                  "' is not an object; skipped");
            continue;
        }
        intermediate.push_back(detail::build_rule(name, entry, false, "",
                                                  "", issues));
    }

    CategoryConversion converted =
        normalize_native_categories(detail::categories_to_json(intermediate));
    result.ok = converted.ok;
    result.json = converted.json;
    result.categories = converted.categories;
    result.issues = std::move(issues);
    result.issues.insert(result.issues.end(), converted.issues.begin(),
                         converted.issues.end());
    return result;
}

} // namespace category_parity
