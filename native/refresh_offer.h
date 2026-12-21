// Classifying a capture offered to an interactive Refresh Address wait.
//
// Pure, platform-free decisions: the UI probes the capture once through the
// normal gated transfer path and passes the job facts, the capture facts and
// the probe facts here.  Nothing in this header performs I/O.
//
// The four outcomes follow the user's decisions:
//   same_resource  adopt silently and keep progress
//   name_differs   same size/class/extension and verified bytes; ask to rename
//   size_differs   same class/extension but the bytes cannot be reused; ask to
//                  restart from scratch (the old partial is deleted only after
//                  an explicit Yes)
//   error          never adopt or prompt; show the reason and keep waiting
#pragma once

#include <string>
#include <string_view>

#include "download_tuning.h"
#include "link_parity.h"

namespace refresh_offer {

enum class Kind { same_resource, name_differs, size_differs, error };

enum class ErrorReason {
    none,
    extension_differs,
    media_class_differs,
    html_response,
    too_small,
    kind_differs,
    size_unknown,
    probe_failed,
};

struct JobFacts {
    std::string filename;
    long long size = 0;  // 0: unknown
    long long done = 0;
};

struct CaptureFacts {
    std::string filename;           // sanitised final/server name
    long long size = -1;            // -1: unknown
    std::string content_type;
    bool probe_ok = false;
    bool identity_equal = false;    // link_parity fingerprint/name equal
    bool bytes_verified = false;    // sampling proved the saved bytes equal
};

struct Decision {
    Kind kind = Kind::error;
    ErrorReason reason = ErrorReason::probe_failed;
};

inline std::string lower(std::string_view text) {
    std::string out(text);
    for (char& ch : out)
        if (ch >= 'A' && ch <= 'Z') ch = char(ch - 'A' + 'a');
    return out;
}

// Last path component's extension, without the dot, lower-cased.
inline std::string extension_of(std::string_view raw) {
    std::string name = lower(raw);
    if (size_t query = name.find_first_of("?#"); query != std::string::npos)
        name.resize(query);
    size_t slash = name.find_last_of("/\\");
    if (slash != std::string::npos) name.erase(0, slash + 1);
    size_t dot = name.find_last_of('.');
    if (dot == std::string::npos || dot + 1 >= name.size()) return "";
    return name.substr(dot + 1);
}

// Small alias table only: the same format under common spellings.  Anything
// else must compare exactly (a real format change is an error).
inline std::string canonical_extension(std::string_view raw) {
    std::string ext = lower(raw);
    if (!ext.empty() && ext.front() == '.') ext.erase(ext.begin());
    if (ext == "jpg") return "jpeg";
    if (ext == "htm") return "html";
    if (ext == "mpg") return "mpeg";
    if (ext == "tif") return "tiff";
    return ext;
}

inline bool manifest_extension(std::string_view raw) {
    const std::string ext = canonical_extension(raw);
    return ext == "m3u8" || ext == "mpd";
}

inline const char* kind_text(Kind kind) {
    switch (kind) {
    case Kind::same_resource: return "same_resource";
    case Kind::name_differs: return "name_differs";
    case Kind::size_differs: return "size_differs";
    case Kind::error: return "error";
    }
    return "error";
}

inline const char* reason_text(ErrorReason reason) {
    switch (reason) {
    case ErrorReason::none: return "none";
    case ErrorReason::extension_differs: return "extension_differs";
    case ErrorReason::media_class_differs: return "media_class_differs";
    case ErrorReason::html_response: return "html_response";
    case ErrorReason::too_small: return "too_small";
    case ErrorReason::kind_differs: return "kind_differs";
    case ErrorReason::size_unknown: return "size_unknown";
    case ErrorReason::probe_failed: return "probe_failed";
    }
    return "probe_failed";
}

inline Decision classify(const JobFacts& job, const CaptureFacts& capture) {
    if (!capture.probe_ok) return {Kind::error, ErrorReason::probe_failed};

    const std::string job_ext = canonical_extension(extension_of(job.filename));
    std::string capture_ext = canonical_extension(extension_of(capture.filename));
    if (capture_ext.empty())
        capture_ext = canonical_extension(
            link_parity::mime_extension(capture.content_type));

    // A playlist and a plain file are different kinds even when both are
    // "video": never adopt one as the other.
    if (manifest_extension(job_ext) != manifest_extension(capture_ext))
        return {Kind::error, ErrorReason::kind_differs};

    if (!job_ext.empty() && !capture_ext.empty() && job_ext != capture_ext)
        return {Kind::error, ErrorReason::extension_differs};

    const link_parity::MediaClass expected =
        link_parity::media_class_from_name(job.filename);
    link_parity::MediaClass found =
        link_parity::media_class_from_mime(capture.content_type);
    if (found == link_parity::MediaClass::unknown)
        found = link_parity::media_class_from_name(capture.filename);
    // A web page instead of a file is an error even when the URL says .mp4.
    if (found == link_parity::MediaClass::text &&
        expected != link_parity::MediaClass::text)
        return {Kind::error, ErrorReason::html_response};
    if (!link_parity::compatible_media_class(expected, found))
        return {Kind::error, ErrorReason::media_class_differs};

    if (capture.size <= 0) return {Kind::error, ErrorReason::size_unknown};
    if (download_tuning::refresh_capture_too_small(capture.size, job.size))
        return {Kind::error, ErrorReason::too_small};

    const bool same_name =
        lower(job.filename) == lower(capture.filename);
    if (job.size > 0) {
        if (capture.size != job.size)
            return {Kind::size_differs, ErrorReason::none};
        if (same_name) return {Kind::same_resource, ErrorReason::none};
        if (capture.bytes_verified || capture.identity_equal)
            return {Kind::name_differs, ErrorReason::none};
        // Equal size and class but the bytes could not be proven identical.
        return {Kind::size_differs, ErrorReason::none};
    }
    // The old size is unknown: only an identity match is safe without bytes.
    if (same_name) return {Kind::same_resource, ErrorReason::none};
    return (capture.bytes_verified || capture.identity_equal)
        ? Decision{Kind::name_differs, ErrorReason::none}
        : Decision{Kind::size_differs, ErrorReason::none};
}

}  // namespace refresh_offer
