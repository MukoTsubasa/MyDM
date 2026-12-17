#pragma once

// Pure planning for the post-assembly ffmpeg remux step (mirrors
// core/media.py:325-335). This header spawns no process, touches no file,
// and performs no filesystem access: the caller supplies the merged output
// path, the resolved remuxer program ("" when shutil.which("ffmpeg")-style
// resolution found nothing), and an injected existence predicate for
// collision-safe output naming. All paths are narrow UTF-8 strings here;
// native/main.cpp converts its wide paths with its existing utf8()/wide()
// helpers at the boundary (see the integration notes at the bottom).
//
// Python semantics being mirrored (core/media.py:325-335):
//   ffmpeg = ffmpeg or shutil.which("ffmpeg")
//   if ffmpeg and container == ".ts":
//       mp4 = dest_dir/stem + ".mp4"
//       subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", merged,
//                       "-c", "copy", "-bsf:a", "aac_adtstoasc", mp4],
//                      check=True, timeout=600)
//       os.remove(merged); merged = mp4
//   except (...CalledProcessError, FileNotFoundError, TimeoutExpired):
//       pass  # keep the .ts file if remuxing is unavailable
//
// Deliberate native hardening beyond Python, per the remux task:
//   * the ffmpeg target is collision-numbered ("name (1).mp4", "name (2).mp4",
//     matching main.cpp's merged-output suffix style) instead of relying on
//     ffmpeg -y to overwrite an unrelated existing .mp4;
//   * input == output (after separator/case/dot normalization) is rejected;
//   * success replaces the original only on a verified exit code 0 AND a
//     non-empty output (classify_remux_result); every failure mode keeps the
//     original .ts and surfaces a warning string for the caller to log.
//
// Execution contract for the caller (next-wave main.cpp wiring): run the
// argv as an ARRAY via CreateProcessW -- never through cmd.exe, system(), or
// a shell-concatenated string. Build the command line with
// join_command_line() below (CommandLineToArgvW-compatible quoting), wait
// with a 600 s timeout (polling the job stop flag), then classify the
// attempt with classify_remux_result(). Shell metacharacters that are legal
// in Windows filenames (& | > < ^ % spaces, apostrophes) are therefore inert:
// each path stays a single quoted argv element. Paths containing a double
// quote or a control character are rejected by this planner fail-closed,
// because they cannot be represented unambiguously for every possible
// CreateProcessW consumer.

#include <cctype>
#include <cstdint>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace remux {

struct Error : std::runtime_error { using std::runtime_error::runtime_error; };

// Python subprocess timeout=600 (seconds), expressed in milliseconds for the
// caller's WaitForSingleObject polling loop.
inline constexpr uint64_t default_timeout_ms = 600000;

inline std::string lower_ascii(std::string value) {
    for (char& c : value)
        if (c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return value;
}

inline std::string trim_ascii(std::string_view s) {
    size_t a = 0, b = s.size();
    while (a < b && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
    while (b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
    return std::string(s.substr(a, b - a));
}

namespace detail {

inline bool has_forbidden_argv_char(std::string_view s) {
    for (unsigned char c : s)
        if (c < 0x20 || c == 0x7f || c == '"') return true;
    return false;
}

// Normalize a Windows-style path for equality checks only (never returned to
// callers): unify separators, ASCII-lowercase, collapse duplicate slashes
// and "." components, and resolve ".." textually where a parent component
// exists to pop. A leading root/drive prefix is preserved so "C:\a" and
// "\a" do not compare equal.
inline std::string normalize_path_key(std::string_view path) {
    std::string p = lower_ascii(std::string(path));
    for (char& c : p)
        if (c == '\\') c = '/';
    std::string prefix;
    size_t pos = 0;
    if (p.size() >= 2 && p[1] == ':' &&
        std::isalpha(static_cast<unsigned char>(p[0]))) {
        prefix = p.substr(0, 2);
        pos = 2;
    }
    bool rooted = pos < p.size() && p[pos] == '/';
    std::vector<std::string> parts;
    while (pos <= p.size()) {
        size_t slash = p.find('/', pos);
        std::string part = p.substr(
            pos, slash == std::string::npos ? std::string::npos : slash - pos);
        if (part == "..") {
            if (!parts.empty() && parts.back() != "..") parts.pop_back();
            else if (!rooted) parts.push_back(part);
        } else if (!part.empty() && part != ".") {
            parts.push_back(part);
        }
        if (slash == std::string::npos) break;
        pos = slash + 1;
    }
    std::string out = prefix;
    if (rooted) out += '/';
    for (size_t i = 0; i < parts.size(); ++i) {
        if (i) out += '/';
        out += parts[i];
    }
    return out;
}

} // namespace detail

// True when both paths denote the same file under separator, case, and
// dot-segment normalization (the comparison argv builders must reject).
inline bool same_path(const std::string& a, const std::string& b) {
    return detail::normalize_path_key(a) == detail::normalize_path_key(b);
}

// Lowercase extension (including the dot) of the final path component, or
// "" when the final component has no dot. Dots in directory names do not
// count; both '/' and '\\' are separators.
inline std::string extension_of(const std::string& path) {
    size_t sep = path.find_last_of("/\\");
    std::string name = sep == std::string::npos ? path : path.substr(sep + 1);
    size_t dot = name.rfind('.');
    if (dot == std::string::npos) return "";
    return lower_ascii(name.substr(dot));
}

inline bool is_ts_path(const std::string& path) {
    return extension_of(path) == ".ts";
}

// Replace the final extension with `ext` (which must include its dot, e.g.
// ".mp4"). Throws remux::Error when the final component has no stem to keep
// (no extension, or a dotfile-like name such as ".ts"), so the caller can
// never silently produce a bare ".mp4".
inline std::string replace_extension(const std::string& path,
                                     const std::string& ext) {
    if (ext.empty() || ext[0] != '.')
        throw Error("remux: replacement extension must include a dot");
    size_t sep = path.find_last_of("/\\");
    size_t dot = path.rfind('.');
    if (dot == std::string::npos || (sep != std::string::npos && dot < sep) ||
        dot == sep + 1)
        throw Error("remux: path has no replaceable extension: '" + path + "'");
    return path.substr(0, dot) + ext;
}

// The exact Python argv (core/media.py:329-331), as a vector the caller
// executes without a shell:
//   [ffmpeg, "-y", "-loglevel", "error", "-i", input,
//    "-c", "copy", "-bsf:a", "aac_adtstoasc", output]
// "-c copy" + the aac_adtstoasc bitstream filter are kept verbatim: the
// filter rewrites AAC-in- donor headers to the FLV/MP4 form only when the
// stream is AAC (ffmpeg no-ops it otherwise), and no re-encode matches the
// Python behaviour and its speed. Throws remux::Error on empty programs or
// paths, on input == output, and on paths containing '"' or control
// characters (see the header comment on shell metacharacters).
inline std::vector<std::string> build_ffmpeg_argv(const std::string& ffmpeg,
                                                  const std::string& input,
                                                  const std::string& output) {
    if (trim_ascii(ffmpeg).empty())
        throw Error("remux: ffmpeg program is empty");
    if (input.empty() || output.empty())
        throw Error("remux: input and output paths must be non-empty");
    if (same_path(input, output))
        throw Error("remux: input and output paths are identical: '" + input + "'");
    for (const std::string* p : {&ffmpeg, &input, &output})
        if (detail::has_forbidden_argv_char(*p))
            throw Error("remux: path contains a quote or control character, "
                        "refusing to build an ffmpeg argv: '" + *p + "'");
    return {ffmpeg, "-y", "-loglevel", "error", "-i", input,
            "-c", "copy", "-bsf:a", "aac_adtstoasc", output};
}

// CommandLineToArgvW-compatible quoting for ONE argv element (Windows rules:
// wrap in quotes when the argument is empty or contains a space, tab, or
// quote; double backslashes that precede a quote or the closing quote;
// backslash-escape embedded quotes). This is the ONLY safe way to hand an
// argv array to CreateProcessW when lpApplicationName is null.
inline std::string quote_command_line_arg(const std::string& arg) {
    if (!arg.empty() &&
        arg.find_first_of(" \t\"") == std::string::npos)
        return arg;
    std::string out = "\"";
    size_t backslashes = 0;
    for (char c : arg) {
        if (c == '\\') { ++backslashes; continue; }
        if (c == '"') {
            out.append(backslashes * 2 + 1, '\\');
            out += '"';
        } else {
            out.append(backslashes, '\\');
            out += c;
        }
        backslashes = 0;
    }
    out.append(backslashes * 2, '\\');
    out += '"';
    return out;
}

// Full CreateProcessW command line for an argv array: each element quoted
// per quote_command_line_arg() and joined with single spaces. main.cpp must
// pass exactly this (wide-converted) as lpCommandLine and must not route it
// through cmd.exe / a shell.
inline std::string join_command_line(const std::vector<std::string>& argv) {
    std::string out;
    for (size_t i = 0; i < argv.size(); ++i) {
        if (i) out += ' ';
        out += quote_command_line_arg(argv[i]);
    }
    return out;
}

// First collision-free variant of `candidate`: candidate itself, then
// "name (1).ext", "name (2).ext", ... (main.cpp's existing numbering style).
// A variant equal to `input` is always skipped, and variants for which the
// injected `exists` predicate returns true are skipped. An empty predicate
// means "no existence information": only the input-equality guard applies.
// Throws remux::Error after 1000 numbered attempts (fail closed rather than
// overwriting or looping forever).
inline std::string unique_output_path(
        const std::string& candidate, const std::string& input,
        const std::function<bool(const std::string&)>& exists = {}) {
    auto usable = [&](const std::string& p) {
        return !same_path(p, input) && (!exists || !exists(p));
    };
    if (usable(candidate)) return candidate;
    std::string ext = extension_of(candidate);
    std::string stem = ext.empty() ? candidate
        : candidate.substr(0, candidate.size() - ext.size());
    for (int n = 1; n <= 1000; ++n) {
        std::string numbered = stem + " (" + std::to_string(n) + ")" + ext;
        if (usable(numbered)) return numbered;
    }
    throw Error("remux: no free output name near '" + candidate + "'");
}

struct Plan {
    bool needed = false; // true: caller should run argv, then classify
    bool rejected = false; // true: invalid request; keep input, log warning
    std::string reason; // machine-readable: "ts-with-ffmpeg" | "ffmpeg-unavailable"
                        // | "not-ts-container" | "empty-input" | "invalid-input-name"
                        // | "unsafe-path"
    std::string warning; // user-facing note for kept/rejected plans; "" when needed,
                         // and "" for the normal not-ts keep (e.g. .mp4 assembly)
    std::string input; // merged path as supplied
    std::string output; // collision-free .mp4 target; only when needed
    std::string ffmpeg; // remuxer program as supplied; only when needed
    std::vector<std::string> argv; // exact ffmpeg argv; only when needed
    uint64_t timeout_ms = default_timeout_ms; // Python timeout=600s
};

// Decide remux vs keep-as-is, mirroring core/media.py:325-335:
//   * ".ts" container + a remuxer program  -> needed (argv + output planned)
//   * ".ts" container + no remuxer         -> keep, warning surfaces
//   * any other container (".mp4", ".m4s", unknown, none) -> keep, no warning
//   * empty input, or a .ts name with no stem -> rejected (keep + warning)
// `exists` is the caller's collision predicate (empty = none known); it is
// only consulted when a remux is actually planned. The planner stats
// nothing itself: "ffmpeg present" is exactly "ffmpeg_program non-empty
// after trimming", i.e. the caller's shutil.which-equivalent result.
inline Plan plan_remux(
        const std::string& input_path, const std::string& ffmpeg_program,
        const std::function<bool(const std::string&)>& exists = {}) {
    Plan plan;
    plan.input = input_path;
    if (trim_ascii(input_path).empty()) {
        plan.rejected = true;
        plan.reason = "empty-input";
        plan.warning = "remux skipped: merged output path is empty";
        return plan;
    }
    if (!is_ts_path(input_path)) {
        plan.reason = "not-ts-container";
        return plan;
    }
    // ".ts" with no usable stem (e.g. "movie/.ts") cannot name an .mp4.
    try {
        (void)replace_extension(input_path, ".mp4");
    } catch (const Error&) {
        plan.rejected = true;
        plan.reason = "invalid-input-name";
        plan.warning = "remux skipped: cannot derive an .mp4 name from '" +
                       input_path + "'";
        return plan;
    }
    std::string ffmpeg = trim_ascii(ffmpeg_program);
    if (ffmpeg.empty()) {
        plan.reason = "ffmpeg-unavailable";
        plan.warning = "ffmpeg not found; keeping .ts output";
        return plan;
    }
    try {
        plan.ffmpeg = ffmpeg;
        plan.output = unique_output_path(
            replace_extension(input_path, ".mp4"), input_path, exists);
        plan.argv = build_ffmpeg_argv(ffmpeg, input_path, plan.output);
    } catch (const Error& e) {
        plan = Plan{};
        plan.input = input_path;
        plan.rejected = true;
        plan.reason = "unsafe-path";
        plan.warning = std::string("remux skipped: ") + e.what();
        return plan;
    }
    plan.needed = true;
    plan.reason = "ts-with-ffmpeg";
    return plan;
}

// What the executor observed when it ran (or tried to run) a Plan's argv.
// The caller fills this from CreateProcessW/process-wait results and the
// post-run output stat; the planner itself never spawns or stats anything.
struct Attempt {
    bool spawned = false; // process was created successfully
    bool timed_out = false; // wait exceeded Plan::timeout_ms; process killed
    bool has_exit_code = false;
    long exit_code = 0; // valid iff has_exit_code
    bool output_exists = false;
    uint64_t output_size = 0; // valid iff output_exists
};

struct Result {
    bool remuxed = false; // true: caller may delete the .ts and keep output
    bool keep_original = true; // true: caller must keep (not delete) input
    std::string final_path; // output when remuxed, otherwise the input path
    std::string reason; // "exit-0-verified" | "remux-not-needed" | "plan-rejected"
                        // | "timeout" | "spawn-failed" | "nonzero-exit"
                        // | "missing-output" | "empty-output"
    std::string warning; // "" iff remuxed; otherwise why the original is kept
};

// Classify a finished attempt. Success REQUIRES a spawned process, no
// timeout, a verified exit code 0, and a non-empty output file; only then
// may the caller replace the original (delete the .ts). Every other outcome
// keeps the original .ts, exactly like the Python except-branch, and the
// caller must delete any partial output. For a not-needed plan the result
// simply echoes the keep decision (warning carried over from the plan).
inline Result classify_remux_result(const Plan& plan, const Attempt& attempt) {
    Result out;
    out.final_path = plan.input;
    if (plan.rejected) {
        out.reason = "plan-rejected";
        out.warning = plan.warning;
        return out;
    }
    if (!plan.needed) {
        out.reason = "remux-not-needed";
        out.warning = plan.warning;
        return out;
    }
    auto keep = [&](const std::string& reason, const std::string& warning) {
        out.reason = reason;
        out.warning = warning;
        return out;
    };
    if (attempt.timed_out)
        return keep("timeout",
                    "ffmpeg remux timed out after " +
                        std::to_string(plan.timeout_ms / 1000) +
                        "s; keeping .ts output");
    if (!attempt.spawned)
        return keep("spawn-failed",
                    "ffmpeg could not be started; keeping .ts output");
    if (!attempt.has_exit_code || attempt.exit_code != 0)
        return keep("nonzero-exit",
                    "ffmpeg exited with code " +
                        std::to_string(attempt.has_exit_code
                                           ? attempt.exit_code : -1) +
                        "; keeping .ts output");
    if (plan.output.empty() || same_path(plan.output, plan.input))
        return keep("missing-output",
                    "ffmpeg output path is missing or identical to the "
                    "input; keeping .ts output");
    if (!attempt.output_exists)
        return keep("missing-output",
                    "ffmpeg reported success but produced no output; "
                    "keeping .ts output");
    if (attempt.output_size == 0)
        return keep("empty-output",
                    "ffmpeg produced an empty output; keeping .ts output");
    out.remuxed = true;
    out.keep_original = false;
    out.final_path = plan.output;
    out.reason = "exit-0-verified";
    return out;
}

// ---------------------------------------------------------------------------
// DRM refusal, mirroring core/media.py:247-254 drm_patterns exactly
// (case-insensitive):
//   r'skd://'                                  FairPlay key URI (skd://)
//   r'com\.apple\.streamingkeydelivery'       FairPlay key delivery
//   r'com\.microsoft\.playready'              PlayReady
//   r'urn:uuid:edef8ba9'                       Widevine system ID prefix
//   r'#EXT-X-KEY:METHOD=(?!NONE|AES-128)'      HLS method other than clear /
//                                              AES-128 (SAMPLE-AES, etc.)
// The last pattern keeps Python's prefix semantics: a METHOD value merely
// STARTING with "NONE" or "AES-128" is not flagged by that pattern.
// media_parity already fails closed at parse time on ContentProtection
// elements, SAMPLE-AES, and DRM-marked key URIs; this pre-download check is
// the line-level belt-and-braces equivalent of the Python refusal, so
// main.cpp can reject a manifest before any segment fetch is issued.
// ---------------------------------------------------------------------------

// Name of the first Python drm_pattern matching `line_or_text`, or nullopt.
// Names: "skd", "fairplay-keydelivery", "playready", "widevine-uuid",
// "hls-key-method".
inline std::optional<std::string> drm_pattern_name(std::string_view line_or_text) {
    std::string s = lower_ascii(std::string(line_or_text));
    if (s.find("skd://") != std::string::npos) return std::string("skd");
    if (s.find("com.apple.streamingkeydelivery") != std::string::npos)
        return std::string("fairplay-keydelivery");
    if (s.find("com.microsoft.playready") != std::string::npos)
        return std::string("playready");
    if (s.find("urn:uuid:edef8ba9") != std::string::npos)
        return std::string("widevine-uuid");
    const std::string marker = "#ext-x-key:method=";
    for (size_t pos = s.find(marker); pos != std::string::npos;
         pos = s.find(marker, pos + marker.size())) {
        std::string_view rest(s.data() + pos + marker.size(),
                              s.size() - pos - marker.size());
        bool clear = rest.substr(0, 4) == "none" ||
                     rest.substr(0, 7) == "aes-128";
        if (!clear) return std::string("hls-key-method");
    }
    return std::nullopt;
}

inline bool has_drm_pattern(std::string_view line_or_text) {
    return drm_pattern_name(line_or_text).has_value();
}

// Line-level scan of a whole manifest body (equivalent to Python's
// re.search over the full text for these patterns, which never span lines).
inline bool manifest_has_drm(std::string_view text) {
    for (size_t pos = 0; pos <= text.size();) {
        size_t end = text.find('\n', pos);
        if (end == std::string::npos) end = text.size();
        if (has_drm_pattern(text.substr(pos, end - pos))) return true;
        if (end == text.size()) break;
        pos = end + 1;
    }
    return false;
}

// Throwing form with Python's exact refusal message
// (core/media.py:254), for callers that already treat remux::Error /
// media_parity::Error as a fail-closed plan rejection.
inline void refuse_if_drm(std::string_view manifest_text) {
    if (manifest_has_drm(manifest_text))
        throw Error("This stream is DRM-protected and cannot be downloaded.");
}

} // namespace remux

// ---------------------------------------------------------------------------
// Next-wave main.cpp integration (documentation only; this header must not
// be wired by editing it to spawn anything):
//   1. After the merged file is fully written and closed in run_media_job
//      (the post-assembly point media_parity.h already documents), resolve
//      ffmpeg the Python way (explicit setting or a PATH search equivalent
//      to shutil.which) and call:
//        auto plan = remux::plan_remux(utf8(output), utf8(ffmpeg_path),
//                                      exists_predicate_using_GetFileAttributesW);
//      Before the plan is built at all, refuse DRM manifests pre-download:
//      remux::refuse_if_drm(manifest) right after fetch_text_app succeeds
//      (media_parity's own parse-time DRM rejection remains the backstop).
//   2. If !plan.needed: log plan.warning when non-empty and finish with the
//      .ts output exactly as today (no behaviour change when ffmpeg absent).
//   3. If plan.needed: build a wide command line from
//      remux::join_command_line(plan.argv) via the existing wide() helper,
//      CreateProcessW(nullptr, command_line, ...), then poll
//      WaitForSingleObject in short slices checking the job `stop` flag;
//      on stop or timeout TerminateProcess and mark timed_out. Total wait
//      budget is plan.timeout_ms (600 s, Python parity).
//   4. Stat the planned output, fill remux::Attempt, and call
//      remux::classify_remux_result(plan, attempt):
//        - remuxed      -> DeleteFileW(input .ts), adopt output as the final
//                          path (db.update_path), done_out/total_out = size;
//        - keep_original -> DeleteFileW(plan.output) to remove any partial
//                          ffmpeg output, log result.warning, keep the .ts
//                          path/size exactly as the current code records
//                          them. The job still completes successfully.
//      Segment-workdir cleanup then proceeds unchanged in both branches.
// ---------------------------------------------------------------------------
