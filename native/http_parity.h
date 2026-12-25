#ifndef MYDM_NATIVE_HTTP_PARITY_H
#define MYDM_NATIVE_HTTP_PARITY_H

// Transfer-policy helpers shared by a future WinHTTP integration. No Win32
// dependencies or I/O: callers must apply reset/retry decisions atomically to
// the partial file AND persisted offsets before sending another request.
// Reference: core/downloader.py (probe, _download_segment, prepare, scheduler).
//
// Integration in native/main.cpp (not performed by this header):
//  - probe_segment_source: parse_content_range on the probe, then
//    select_validator(ETag, Last-Modified); never infer ranges from a 200.
//  - transfer_segment / run_download_once: classify_http(status,
//    peer_progress), assess_response(...) BEFORE opening/truncating/writing the
//    response body; feed WinHTTP wide header strings and saved_validator(row.
//    validator). For a segment retry at offset zero set has_saved_bytes if ANY
//    other persisted segment contains bytes. restart_zero means discard ALL
//    saved offsets/partials and request a fresh full 200, not append to 206.
//    retry_without_if_range gets one additional plain-range attempt, and a
//    200 or unvalidated 206 after that still restarts from zero.
//  - try_segmented / refresh_expired_link: use may_preserve_partial before
//    reusing checkpoints, including completed segments; matching filename,
//    URL, fingerprint, or size alone is never enough.
//  - ranged download redirects: assess_download_redirect (below) is
//    policy-only. Disable WinHTTP automatic redirects on transfer_segment
//    and the single-stream resume request (WINHTTP_DISABLE_REDIRECTS, as
//    the probe fetch path already does); on a 301/302/307/308 checkpoint
//    first, absolutize Location with capture_parity::resolve_redirect_target,
//    assess, reprobe the target with probe_segment_source, assess again
//    with the reprobe result, and only then resume from the checkpoint
//    (validator+total matched) or discard every segment/partial and
//    restart from zero. Never let WinHTTP silently follow a ranged
//    redirect: the Range/If-Range would otherwise apply to a new origin.
//  - read loops: at_eof distinguishes an unknown-size full stream from a
//    short known-length stream; on restart_zero truncate before retry; keep
//    actual committed offsets for retry_from_offset. On unknown-size success
//    persist final size = current. Apply retry_delay only to retryable/busy
//    responses, cap worker retries at max_attempts and respect stop/pause.
//  - download: queue_backoff is independent of worker retries and is NOT a
//    license to refresh every error; refresh only needs_refresh/auth_required.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <limits>
#include <optional>
#include <string>
#include <string_view>

namespace http_parity {

enum class HttpDisposition {
    success, retryable, server_busy, auth_required, needs_refresh,
    range_416, fatal
};

// "peer_progress" corresponds to _classify_refusal(): another active request,
// or data seen within the last three seconds. Do not assume every 403 is expiry.
inline HttpDisposition classify_http(int status, bool peer_progress = false) {
    if (status == 200 || status == 206) return HttpDisposition::success;
    if (status == 416) return HttpDisposition::range_416;
    if (status == 401 || status == 407) return HttpDisposition::auth_required;
    if (status == 403 || status == 410)
        return peer_progress ? HttpDisposition::server_busy
                             : HttpDisposition::needs_refresh;
    if (status == 408 || status == 425 || status == 429 ||
        (status >= 500 && status < 600))
        return HttpDisposition::retryable;
    return HttpDisposition::fatal; // includes 404 and unhandled redirects/2xx
}

inline std::string_view error_code(HttpDisposition disposition) {
    switch (disposition) {
    case HttpDisposition::success: return "";
    case HttpDisposition::retryable: return "HTTP_RETRYABLE";
    case HttpDisposition::server_busy: return "SERVER_BUSY";
    case HttpDisposition::auth_required: return "AUTH_REQUIRED";
    case HttpDisposition::needs_refresh: return "NEEDS_REFRESH";
    case HttpDisposition::range_416: return "RANGE_416";
    case HttpDisposition::fatal: return "HTTP_FATAL";
    }
    return "HTTP_FATAL";
}

// A 403/410 refusal is SERVER_BUSY only when another worker advanced during
// THIS attempt. `epoch` is a monotonic shared counter incremented by every
// worker's committed bytes; `own_written` is what this worker wrote itself.
// The epoch never resets, so the subtraction cannot wrap or go stale.
inline bool peer_advanced(std::uint64_t epoch_before, std::uint64_t epoch_after,
                          std::uint64_t own_written) {
    return epoch_after >= epoch_before &&
           epoch_after - epoch_before > own_written;
}

// Rank persisted terminal failure codes when concurrent segments fail:
// refreshable link errors outrank every other failure so one segment's
// expired link is not masked by a concurrent generic/disk/HTTP error. Ties
// keep the first recorded failure; an empty code ranks lowest.
template <typename Char>
int failure_priority(std::basic_string_view<Char> code) {
    auto equals = [&](const char* want) {
        std::size_t i = 0;
        for (; want[i]; ++i)
            if (i >= code.size() || code[i] != Char(want[i])) return false;
        return i == code.size();
    };
    if (equals("NEEDS_REFRESH") || equals("AUTH_REQUIRED")) return 2;
    return code.empty() ? 0 : 1;
}

namespace detail {
template <typename Char>
constexpr bool digit(Char c) { return c >= Char('0') && c <= Char('9'); }

template <typename Char>
constexpr bool ows(Char c) { return c == Char(' ') || c == Char('\t'); }

template <typename Char>
std::basic_string_view<Char> trim(std::basic_string_view<Char> text) {
    while (!text.empty() && ows(text.front())) text.remove_prefix(1);
    while (!text.empty() && ows(text.back())) text.remove_suffix(1);
    return text;
}

template <typename Char>
bool unsigned_decimal(std::basic_string_view<Char> text, std::uint64_t& value) {
    if (text.empty()) return false;
    std::uint64_t n = 0;
    for (Char c : text) {
        if (!digit(c) ||
            n > (std::numeric_limits<std::uint64_t>::max() -
                 std::uint64_t(c - Char('0'))) / 10)
            return false;
        n = n * 10 + std::uint64_t(c - Char('0'));
    }
    value = n;
    return true;
}

template <typename Char>
bool ascii_equal(std::basic_string_view<Char> value, const char* literal) {
    for (Char c : value) {
        if (!*literal || c != Char(*literal++)) return false;
    }
    return *literal == '\0';
}

template <typename Char>
bool field(std::basic_string_view<Char> text, std::size_t at,
           const char* literal) {
    for (; *literal; ++literal, ++at)
        if (at >= text.size() || text[at] != Char(*literal)) return false;
    return true;
}

template <typename Char>
int two_digits(std::basic_string_view<Char> text, std::size_t at) {
    if (at + 1 >= text.size() || !digit(text[at]) || !digit(text[at + 1]))
        return -1;
    return int(text[at] - Char('0')) * 10 + int(text[at + 1] - Char('0'));
}
} // namespace detail

struct ContentRange {
    std::uint64_t first, last, total; // inclusive, known total only
};

// Only "bytes FIRST-LAST/TOTAL" is useful for a resumable 206. Reject
// unknown totals, unsatisfied ranges, trailing garbage, reversed/overflowing
// offsets, and control characters; no prefix-only or integer-prefix parsing.
template <typename Char>
std::optional<ContentRange> parse_content_range(std::basic_string_view<Char> raw) {
    auto text = detail::trim(raw);
    if (!detail::field(text, 0, "bytes") || text.size() < 7 ||
        !detail::ows(text[5])) return std::nullopt;
    std::size_t at = 5;
    while (at < text.size() && detail::ows(text[at])) ++at;
    const auto dash = text.find(Char('-'), at);
    if (dash == text.npos) return std::nullopt;
    const auto slash = text.find(Char('/'), dash + 1);
    if (slash == text.npos) return std::nullopt;
    ContentRange result{};
    if (!detail::unsigned_decimal(text.substr(at, dash - at), result.first) ||
        !detail::unsigned_decimal(text.substr(dash + 1, slash - dash - 1),
                                  result.last) ||
        !detail::unsigned_decimal(text.substr(slash + 1), result.total) ||
        !result.total || result.first > result.last ||
        result.last >= result.total ||
        result.total > std::uint64_t(std::numeric_limits<std::int64_t>::max()))
        return std::nullopt;
    return result;
}
template <typename Char>
std::optional<ContentRange> parse_content_range(const Char* text) {
    return text ? parse_content_range(std::basic_string_view<Char>(text))
                : std::nullopt;
}

template <typename Char>
std::optional<std::uint64_t> parse_content_length(
    std::basic_string_view<Char> text) {
    std::uint64_t value = 0;
    if (!detail::unsigned_decimal(detail::trim(text), value) ||
        value > std::uint64_t(std::numeric_limits<std::int64_t>::max()))
        return std::nullopt;
    return value;
}

enum class ValidatorKind { none, strong_etag, last_modified, synthetic_size };
template <typename Char>
struct Validator {
    ValidatorKind kind = ValidatorKind::none;
    std::basic_string<Char> value; // owns WinHTTP header text across requests
    explicit operator bool() const { return kind != ValidatorKind::none; }
};

// Identity order: Last-Modified (an HTTP-date) is the stable identity when
// present -- mirrors and edges of one file disagree on ETags. An ETag is still
// recorded as the fallback when no usable date exists, but it is never the
// preferred identity. Only a well-formed IMF-fixdate is usable; a weak ETag is
// never usable.
template <typename Char>
std::optional<std::chrono::sys_seconds> parse_http_date(
    std::basic_string_view<Char> raw) {
    auto text = detail::trim(raw);
    if (text.size() != 29 || text[3] != Char(',') || text[4] != Char(' ') ||
        text[7] != Char(' ') || text[11] != Char(' ') ||
        text[16] != Char(' ') || text[19] != Char(':') ||
        text[22] != Char(':') || text[25] != Char(' ') ||
        !detail::field(text, 26, "GMT"))
        return std::nullopt;
    constexpr const char* months[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
    constexpr const char* weekdays[] = {"Sun", "Mon", "Tue", "Wed", "Thu",
        "Fri", "Sat"};
    int month = 0, weekday = -1;
    for (int i = 0; i != 12; ++i)
        if (detail::field(text, 8, months[i])) month = i + 1;
    for (int i = 0; i != 7; ++i)
        if (detail::field(text, 0, weekdays[i])) weekday = i;
    int day = detail::two_digits(text, 5);
    int year1 = detail::two_digits(text, 12);
    int year2 = detail::two_digits(text, 14);
    int hour = detail::two_digits(text, 17);
    int minute = detail::two_digits(text, 20);
    int second = detail::two_digits(text, 23);
    if (!month || weekday < 0 || day < 1 || year1 < 0 || year2 < 0 ||
        hour < 0 || hour > 23 || minute < 0 || minute > 59 ||
        second < 0 || second > 59) return std::nullopt;
    const auto date = std::chrono::year{year1 * 100 + year2} /
                      std::chrono::month{unsigned(month)} /
                      std::chrono::day{unsigned(day)};
    if (!date.ok()) return std::nullopt;
    auto days = std::chrono::sys_days{date};
    if (std::chrono::weekday{days}.c_encoding() != unsigned(weekday))
        return std::nullopt;
    return days + std::chrono::hours{hour} + std::chrono::minutes{minute} +
           std::chrono::seconds{second};
}

template <typename Char>
Validator<Char> select_validator(std::basic_string_view<Char> etag,
                                 std::basic_string_view<Char> last_modified) {
    last_modified = detail::trim(last_modified);
    if (parse_http_date(last_modified))
        return {ValidatorKind::last_modified,
                std::basic_string<Char>(last_modified)};
    etag = detail::trim(etag);
    if (etag.size() >= 2 && etag.front() == Char('"') &&
        etag.back() == Char('"')) {
        bool valid = true;
        for (std::size_t i = 1; i + 1 < etag.size(); ++i)
            if (etag[i] == Char('"') || etag[i] < Char(' ') ||
                etag[i] == Char(127)) valid = false;
        if (valid) return {ValidatorKind::strong_etag,
                           std::basic_string<Char>(etag)};
    }
    return {};
}

// Synthetic size validator for captured jobs whose server sends no usable
// ETag/Last-Modified: "size:<total>". It is distinguishable from a quoted ETag
// or an HTTP date and proves only that the source TOTAL did not change -- never
// a byte identity -- so it is never sent as If-Range.
template <typename Char>
bool is_synthetic_size_validator(std::basic_string_view<Char> value) {
    const Char prefix[] = {Char('s'), Char('i'), Char('z'), Char('e'), Char(':')};
    return value.size() > 5 &&
           value.substr(0, 5) == std::basic_string_view<Char>(prefix, 5);
}
template <typename Char>
std::uint64_t synthetic_size_total(std::basic_string_view<Char> value) {
    if (!is_synthetic_size_validator(value)) return 0;
    std::uint64_t total = 0;
    for (std::size_t i = 5; i < value.size(); ++i) {
        const Char c = value[i];
        if (c < Char('0') || c > Char('9')) return 0;
        total = total * 10 + std::uint64_t(c - Char('0'));
    }
    return total;
}
template <typename Char>
std::basic_string<Char> synthetic_size_validator(std::uint64_t total) {
    const Char prefix[] = {Char('s'), Char('i'), Char('z'), Char('e'), Char(':')};
    std::basic_string<Char> out(prefix, 5);
    for (char digit : std::to_string(total)) out.push_back(Char(digit));
    return out;
}

template <typename Char>
bool matching_validator(const Validator<Char>& saved, const Validator<Char>& live) {
    return saved && live && saved.kind == live.kind && saved.value == live.value;
}

// S8 ignore_last_modified: a date-only change is not a representation change.
// ETag values are still compared exactly.
template <typename Char>
bool matching_validator(const Validator<Char>& saved,
                        const Validator<Char>& live,
                        bool ignore_last_modified) {
    if (ignore_last_modified && saved && live &&
        saved.kind == ValidatorKind::last_modified &&
        live.kind == ValidatorKind::last_modified)
        return true;
    return matching_validator(saved, live);
}

// Resume decision: a size mismatch is a hard change; a validator mismatch at
// the same size is only soft (it may be an unstable edge/mirror tag) and is
// resolved by sampling the bytes before discarding anything.
enum class SourceIdentity { same, soft_mismatch, hard_changed };

template <typename Char>
SourceIdentity compare_saved_source(
        std::uint64_t saved_total, std::uint64_t fresh_total,
        std::basic_string_view<Char> saved_validator,
        std::basic_string_view<Char> fresh_validator,
        bool ignore_last_modified = false) {
    if (saved_total && fresh_total && saved_total != fresh_total)
        return SourceIdentity::hard_changed;
    if (saved_validator == fresh_validator) return SourceIdentity::same;
    if (ignore_last_modified && !saved_validator.empty() &&
        !fresh_validator.empty() &&
        parse_http_date(saved_validator) && parse_http_date(fresh_validator))
        return SourceIdentity::same;
    return SourceIdentity::soft_mismatch;
}

// Python sends If-Range whenever a validator exists (downloader.py:318-319,
// 695). ignore_last_modified relaxes the post-response comparison only; it
// must never drop the precondition, or a 206 from a changed same-size
// representation could splice old bytes.
template <typename Char>
bool send_if_range(const Validator<Char>& saved, bool /*ignore_last_modified*/) {
    // A synthetic size validator is not a real entity tag: If-Range with it
    // would be meaningless (and could hide a changed representation).
    return saved.kind == ValidatorKind::strong_etag ||
           saved.kind == ValidatorKind::last_modified;
}

// Persist the validator kind alongside its value when possible. For legacy
// native_jobs.validator fields, recognize a strong quoted ETag or valid date.
template <typename Char>
Validator<Char> saved_validator(std::basic_string_view<Char> value) {
    if (is_synthetic_size_validator(value))
        return {ValidatorKind::synthetic_size,
                std::basic_string<Char>(value)};
    return select_validator(value, value);
}

enum class RangeDecision {
    accept, restart_zero, retry_without_if_range, range_416, protocol_error,
    restart_confirm
};
struct RangeRequest {
    std::uint64_t start = 0;
    std::optional<std::uint64_t> end; // inclusive; nullopt = open-ended
    std::uint64_t known_total = 0; // zero = unknown
    bool ranged = false;
    bool sent_if_range = false;
    bool has_saved_bytes = false; // includes other segments even if start == 0
    // S8: do not restart/discard on a date-only validator change.
    bool ignore_last_modified = false;
};

// Call before writing *any* response bytes. A 200 for a range request must
// discard every saved segment and start sequentially at zero. The optional
// plain-range retry mirrors Python's CDN If-Range workaround, but MUST NOT
// append bytes unless the subsequent 206 independently matches the validator.
template <typename Char>
RangeDecision assess_response(
    int status, RangeRequest request,
    std::basic_string_view<Char> content_range,
    std::basic_string_view<Char> content_length,
    const Validator<Char>& saved, const Validator<Char>& live) {
    if (status == 416) return RangeDecision::range_416;
    if (!request.ranged) {
        if (status != 200) return RangeDecision::protocol_error;
        if (request.has_saved_bytes) return RangeDecision::restart_zero;
        if (request.known_total) {
            auto length = parse_content_length(content_length);
            if (!content_length.empty() &&
                (!length || *length != request.known_total))
                return RangeDecision::protocol_error;
        }
        return RangeDecision::accept;
    }
    if ((request.end && *request.end < request.start) ||
        (request.known_total && (request.start >= request.known_total ||
            (request.end && *request.end >= request.known_total))))
        return RangeDecision::protocol_error;
    if (status == 200) {
        if (request.sent_if_range && saved.kind == ValidatorKind::strong_etag)
            return RangeDecision::retry_without_if_range;
        // A server that ignored Range cannot be resumed without discarding
        // saved bytes; never auto-reset here. The caller retries the ranged
        // request (with no If-Range) and then asks the user before restarting.
        if (request.has_saved_bytes || request.start > 0 || request.known_total)
            return RangeDecision::restart_confirm;
        return RangeDecision::accept;
    }
    if (status != 206) return RangeDecision::protocol_error;
    auto range = parse_content_range(content_range);
    if (!range || range->first != request.start ||
        (request.end && range->last != *request.end))
        return RangeDecision::protocol_error;
    const auto length = parse_content_length(content_length);
    if (!content_length.empty() &&
        (!length || *length != range->last - range->first + 1))
        return RangeDecision::protocol_error;
    // A 206 whose total differs from the saved total cannot resume the old
    // bytes; ask for a restart rather than silently mixing representations.
    if (request.known_total && range->total != request.known_total)
        return RangeDecision::restart_confirm;
    // A partial prefix, including bytes saved in another segment while
    // requesting offset zero, requires the SAME trustworthy validator and a
    // known total.
    if ((request.has_saved_bytes || request.start > 0) && !request.known_total)
        return RangeDecision::restart_confirm;
    if ((request.has_saved_bytes || request.start > 0 || saved) &&
        !matching_validator(saved, live, request.ignore_last_modified) &&
        // A synthetic validator can only be re-confirmed by the total.
        !(saved.kind == ValidatorKind::synthetic_size &&
          synthetic_size_total(std::basic_string_view<Char>(saved.value)) ==
              range->total))
        return RangeDecision::restart_confirm;
    return RangeDecision::accept;
}

// Used in prepare(), refresh_expired_link(), and completed-segment re-probe:
// a matching filename/fingerprint or size alone never validates old bytes.
// etag_is_soft is for the refresh path only: an ETag-described partial at the
// same size may be kept so the byte-sampling resume check can decide, because
// an ETag is never an identity. Everywhere bytes could be spliced directly the
// default strict comparison stays.
template <typename Char>
bool may_preserve_partial(std::uint64_t saved_size,
                          std::uint64_t live_size,
                          const Validator<Char>& saved,
                          const Validator<Char>& live,
                          bool ignore_last_modified = false,
                          bool etag_is_soft = false) {
    if (!saved_size || saved_size != live_size) return false;
    if (matching_validator(saved, live, ignore_last_modified)) return true;
    return etag_is_soft &&
        (saved.kind == ValidatorKind::strong_etag ||
         live.kind == ValidatorKind::strong_etag);
}

// ---- Connect / Send-GET loop decisions (pure, no I/O) ---------------------
// N attempts before handing off to the browser-assisted refresh.
inline constexpr int kConnectAttempts = 4;
inline constexpr int kConnectRetryAfterCapSeconds = 30;

enum class ConnectRetry { retry_origin, refresh, fail };

// One failed connect / first-byte attempt. A signed hint that 401/403/410s is
// dropped and the durable URL retried; a range-ignoring 200 where a 206 was
// already proven retries; transient transport/5xx/429/408 retries the origin;
// a pinning/public-only rejection and everything else keep the terminal
// classification.
inline ConnectRetry classify_connect_attempt(
        int http_status, bool transport_error, bool hint_used,
        bool range_was_proven, bool range_ignored_200, bool network_rejected,
        bool disk_error = false) {
    if (disk_error || network_rejected) return ConnectRetry::fail;
    if (range_ignored_200 && range_was_proven) return ConnectRetry::retry_origin;
    if (http_status == 401 || http_status == 403 || http_status == 410)
        return hint_used ? ConnectRetry::retry_origin : ConnectRetry::refresh;
    if (transport_error || http_status == 408 || http_status == 429 ||
        (http_status >= 500 && http_status < 600))
        return ConnectRetry::retry_origin;
    return ConnectRetry::fail;
}

// 1s, 2s, 4s (capped at the first three steps), but never shorter than an
// advertised Retry-After, itself capped.
inline int connect_backoff_ms(int attempt, int retry_after_seconds = 0,
                              int retry_after_cap_seconds =
                                  kConnectRetryAfterCapSeconds) {
    int step = attempt < 0 ? 0 : (attempt > 2 ? 2 : attempt);
    int millis = 1000 << step; // 1000, 2000, 4000
    if (retry_after_seconds > 0) {
        int capped = retry_after_seconds > retry_after_cap_seconds
            ? retry_after_cap_seconds : retry_after_seconds;
        if (capped * 1000 > millis) millis = capped * 1000;
    }
    return millis;
}

// ---- Ranged download redirect policy (pure, no I/O) -----------------------
// A segment request (transfer_segment) and a single-stream resume request
// both carry Range (and If-Range when a validator is saved). If WinHTTP
// follows a redirect automatically, that range silently lands on a
// different resource/origin and new bytes get mixed into the old partial.
// This policy decides, per hop, whether following is allowed at all:
//
//  Phase 1 (no reprobe supplied): a followable hop yields follow_reprobe.
//    The caller must checkpoint the current offset, absolutize Location
//    (capture_parity::resolve_redirect_target; this header deliberately
//    does not duplicate that RFC 3986 logic and rejects non-absolute
//    targets), and re-probe the target (probe_segment_source in main.cpp)
//    BEFORE writing any byte from the new origin. Captured headers and
//    dedicated cookies are kept only for a same-origin hop; Range/If-Range
//    are NOT kept yet (keep_range_if_range=false).
//  Phase 2 (has_reprobe=true, with the reprobed total + validator): the
//    checkpoint is preserved only when may_preserve_partial() matches the
//    saved validator and total (resume_from_checkpoint with Range/If-Range
//    re-enabled). Any mismatch yields restart_zero: the caller must
//    discard ALL segment checkpoints and the partial file, adopt the
//    reprobed total/validator, and start fresh -- never append new-origin
//    bytes to old offsets. With no saved bytes there is nothing to mix,
//    so a successful reprobe simply proceeds with fresh segment bounds.
//
// Downloads are GET only: the method stays GET on every followable hop
// (301/302/307/308), a non-GET input method is rejected, and https->http
// downgrades are rejected. The hop budget is kMaxDownloadRedirectHops,
// the same value as capture_parity::kMaxRedirectHops (10); hops_followed
// counts redirects already taken, shared across the retry loop of one
// download attempt. This function is only for ranged requests; a fresh
// non-ranged GET is the probe path's business, not this policy's.
inline constexpr std::size_t kMaxDownloadRedirectHops = 10;

enum class DownloadRedirectAction { follow_reprobe, restart_zero, reject };
enum class DownloadRedirectReason {
    none,
    non_ranged_request,
    unsupported_method,
    invalid_redirect_status,
    missing_location,
    invalid_url,
    https_downgrade,
    too_many_redirects,
    validator_mismatch,
    total_mismatch
};

inline const char* download_redirect_action_name(DownloadRedirectAction action) {
    switch (action) {
    case DownloadRedirectAction::follow_reprobe: return "follow_reprobe";
    case DownloadRedirectAction::restart_zero: return "restart_zero";
    case DownloadRedirectAction::reject: return "reject";
    }
    return "reject";
}
inline std::string_view download_redirect_reason_name(
    DownloadRedirectReason reason) {
    switch (reason) {
    case DownloadRedirectReason::none: return "none";
    case DownloadRedirectReason::non_ranged_request: return "non_ranged_request";
    case DownloadRedirectReason::unsupported_method: return "unsupported_method";
    case DownloadRedirectReason::invalid_redirect_status:
        return "invalid_redirect_status";
    case DownloadRedirectReason::missing_location: return "missing_location";
    case DownloadRedirectReason::invalid_url: return "invalid_url";
    case DownloadRedirectReason::https_downgrade: return "https_downgrade";
    case DownloadRedirectReason::too_many_redirects: return "too_many_redirects";
    case DownloadRedirectReason::validator_mismatch: return "validator_mismatch";
    case DownloadRedirectReason::total_mismatch: return "total_mismatch";
    }
    return "invalid_url";
}

namespace detail {
template <typename Char>
Char ascii_lower_char(Char c) {
    return (c >= Char('A') && c <= Char('Z')) ? Char(c - Char('A') + Char('a'))
                                              : c;
}
template <typename Char>
bool ascii_equal_fold_char(std::basic_string_view<Char> value,
                           const char* literal) {
    if (value.size() != std::char_traits<char>::length(literal)) return false;
    for (std::size_t i = 0; i < value.size(); ++i)
        if (ascii_lower_char(value[i]) != ascii_lower_char(Char(literal[i])))
            return false;
    return true;
}
template <typename Char>
struct ParsedOrigin {
    bool https = false;
    std::basic_string<Char> host; // lowercased, brackets stripped for IPv6
    std::uint64_t port = 0;       // effective port (scheme default applied)
};
// Absolute http(s) origin only: scheme://authority, no userinfo, no
// whitespace/control/backslash anywhere. Relative references are the
// caller's job (resolve_redirect_target) and are rejected here.
template <typename Char>
std::optional<ParsedOrigin<Char>> parse_absolute_origin(
    std::basic_string_view<Char> raw) {
    auto text = trim(raw);
    if (text.empty()) return std::nullopt;
    for (Char c : text)
        if (c <= Char(' ') || c == Char(127) || c == Char('\\'))
            return std::nullopt;
    const std::size_t colon = text.find(Char(':'));
    if (colon == std::string_view::npos || colon + 2 >= text.size() ||
        text[colon + 1] != Char('/') || text[colon + 2] != Char('/'))
        return std::nullopt;
    const auto scheme = text.substr(0, colon);
    const bool is_https = ascii_equal_fold_char(scheme, "https");
    if (!is_https && !ascii_equal_fold_char(scheme, "http"))
        return std::nullopt;
    const std::size_t begin = colon + 3;
    std::size_t end = begin;
    while (end < text.size() && text[end] != Char('/') &&
           text[end] != Char('?') && text[end] != Char('#'))
        ++end;
    const auto authority = text.substr(begin, end - begin);
    if (authority.empty() ||
        authority.find(Char('@')) != std::string_view::npos)
        return std::nullopt;
    ParsedOrigin<Char> out;
    out.https = is_https;
    out.port = is_https ? 443 : 80;
    std::basic_string_view<Char> host_part = authority;
    std::basic_string_view<Char> port_part;
    bool has_port = false;
    if (authority.front() == Char('[')) {
        const std::size_t close = authority.find(Char(']'));
        if (close == std::string_view::npos || close == 1) return std::nullopt;
        host_part = authority.substr(1, close - 1);
        if (host_part.find(Char(':')) == std::string_view::npos)
            return std::nullopt; // bracketed hosts are IPv6 literals here
        if (close + 1 < authority.size()) {
            if (authority[close + 1] != Char(':')) return std::nullopt;
            port_part = authority.substr(close + 2);
            has_port = true;
        }
    } else {
        const std::size_t pcolon = authority.find(Char(':'));
        if (pcolon != std::string_view::npos) {
            host_part = authority.substr(0, pcolon);
            port_part = authority.substr(pcolon + 1);
            has_port = true;
        }
    }
    if (host_part.empty() || host_part.front() == Char('.') ||
        host_part.back() == Char('.'))
        return std::nullopt;
    for (Char c : host_part) {
        const Char low = ascii_lower_char(c);
        const bool ok = (low >= Char('a') && low <= Char('z')) ||
                        (low >= Char('0') && low <= Char('9')) ||
                        c == Char('.') || c == Char('-') || c == Char(':') ||
                        c == Char('%');
        if (!ok) return std::nullopt;
    }
    out.host.assign(host_part.begin(), host_part.end());
    for (Char& c : out.host) c = ascii_lower_char(c);
    if (has_port) {
        std::uint64_t port = 0;
        if (!unsigned_decimal(port_part, port) || !port || port > 65535)
            return std::nullopt;
        out.port = port;
    }
    return out;
}
} // namespace detail

template <typename Char>
struct DownloadRedirectInput {
    RangeRequest range{}; // ranged request that received the redirect
    int status = 0;
    std::basic_string_view<Char> current_url{};
    // Absolute target only (caller ran resolve_redirect_target). A relative
    // or otherwise non-absolute string is rejected, never repaired here.
    std::basic_string_view<Char> target_url{};
    std::basic_string_view<Char> method{}; // empty means GET (downloads)
    std::size_t hops_followed = 0;         // redirects already taken
    std::size_t max_hops = kMaxDownloadRedirectHops;
    // Phase 2: set once the target has been re-probed (total + validator
    // from a Range bytes=0-0 probe, e.g. probe_segment_source).
    bool has_reprobe = false;
    std::uint64_t reprobed_total = 0; // zero = unknown
    Validator<Char> saved_validator{};
    Validator<Char> reprobed_validator{};
    // S8: date-only validator changes are not representation changes here
    // either (ETag and size logic unchanged).
    bool ignore_last_modified = false;
};

struct DownloadRedirectDecision {
    DownloadRedirectAction action = DownloadRedirectAction::reject;
    DownloadRedirectReason reason = DownloadRedirectReason::invalid_redirect_status;
    bool reprobe_required = false;  // phase 1: probe target before any byte
    bool preserve_partial = false;  // phase 2 match: checkpoint bytes are valid
    bool resume_from_checkpoint = false; // == preserve_partial
    bool restart_from_zero = false; // discard all checkpoints + partial first
    bool same_origin = false;
    bool keep_captured_headers = false;    // captured headers (never credentials)
    bool keep_headers_same_origin = false; // == keep_captured_headers
    bool forward_dedicated_cookies = false; // same-origin only
    bool drop_captured_headers = false;
    bool drop_cookies = false;
    // Range/If-Range may be sent to the target only after a reprobe that
    // matched the checkpoint (preserve_partial); it is false in phase 1
    // and whenever the download restarts from zero.
    bool keep_range_if_range = false;
    const char* next_method = ""; // "GET" whenever action != reject
    std::size_t hops_followed = 0; // incl. this hop unless rejected
};

template <typename Char>
DownloadRedirectDecision assess_download_redirect(
    const DownloadRedirectInput<Char>& input) {
    DownloadRedirectDecision d;
    d.hops_followed = input.hops_followed;
    auto reject = [&](DownloadRedirectReason reason) {
        d.action = DownloadRedirectAction::reject;
        d.reason = reason;
        d.reprobe_required = d.preserve_partial = d.resume_from_checkpoint =
            d.restart_from_zero = d.keep_range_if_range = false;
        d.next_method = "";
        return d;
    };
    if (!input.range.ranged)
        return reject(DownloadRedirectReason::non_ranged_request);
    if (!input.method.empty() &&
        !detail::ascii_equal_fold_char(input.method, "GET"))
        return reject(DownloadRedirectReason::unsupported_method);
    if (input.status != 301 && input.status != 302 && input.status != 307 &&
        input.status != 308)
        return reject(DownloadRedirectReason::invalid_redirect_status);
    if (detail::trim(input.target_url).empty())
        return reject(DownloadRedirectReason::missing_location);
    if (input.hops_followed >= input.max_hops)
        return reject(DownloadRedirectReason::too_many_redirects);
    const auto current = detail::parse_absolute_origin(input.current_url);
    const auto target = detail::parse_absolute_origin(input.target_url);
    if (!current || !target)
        return reject(DownloadRedirectReason::invalid_url);
    if (current->https && !target->https)
        return reject(DownloadRedirectReason::https_downgrade);

    d.same_origin = current->https == target->https &&
                    current->port == target->port &&
                    current->host == target->host;
    // Captured headers/cookies never cross an origin (an http->https
    // upgrade is also a new origin: scheme and effective port change).
    d.keep_captured_headers = d.keep_headers_same_origin = d.same_origin;
    d.forward_dedicated_cookies = d.same_origin;
    d.drop_captured_headers = !d.same_origin;
    d.drop_cookies = !d.same_origin;
    d.next_method = "GET";
    d.hops_followed = input.hops_followed + 1;

    if (!input.has_reprobe) {
        d.action = DownloadRedirectAction::follow_reprobe;
        d.reason = DownloadRedirectReason::none;
        d.reprobe_required = true; // total + validator before any byte
        return d;
    }
    const RangeRequest& range = input.range;
    const bool any_saved = range.has_saved_bytes || range.start > 0;
    if (!any_saved) {
        // Nothing written yet: nothing can be mixed. The caller derives
        // fresh segment bounds from the reprobed total.
        d.action = DownloadRedirectAction::follow_reprobe;
        d.reason = DownloadRedirectReason::none;
        return d;
    }
    const bool beyond =
        input.reprobed_total && range.start >= input.reprobed_total;
    if (!beyond &&
        may_preserve_partial(range.known_total, input.reprobed_total,
                             input.saved_validator,
                             input.reprobed_validator, input.ignore_last_modified)) {
        d.action = DownloadRedirectAction::follow_reprobe;
        d.reason = DownloadRedirectReason::none;
        d.preserve_partial = d.resume_from_checkpoint = true;
        d.keep_range_if_range = true; // revalidated: same representation
        return d;
    }
    d.action = DownloadRedirectAction::restart_zero;
    d.restart_from_zero = true;
    d.reason = matching_validator(input.saved_validator,
                                  input.reprobed_validator)
                   ? DownloadRedirectReason::total_mismatch
                   : DownloadRedirectReason::validator_mismatch;
    return d;
}

enum class ReadDecision { complete, retry_from_offset, restart_zero, protocol_error };
// "current" is the next byte after bytes actually committed, not the number
// received. Unknown-size sequential EOF is a valid completion (including 0
// bytes); a known-length short read is NEVER a successful completion.
inline ReadDecision at_eof(bool ranged, std::uint64_t request_start,
                           std::uint64_t current, std::uint64_t total,
                           std::optional<std::uint64_t> range_end = {}) {
    if (current < request_start || (total && current > total))
        return ReadDecision::protocol_error;
    if (ranged) {
        if (!range_end || *range_end < request_start ||
            *range_end == std::numeric_limits<std::uint64_t>::max() ||
            (total && *range_end >= total) || current > *range_end + 1)
            return ReadDecision::protocol_error;
        return current == *range_end + 1 ? ReadDecision::complete
                                         : ReadDecision::retry_from_offset;
    }
    if (!total || current == total) return ReadDecision::complete;
    // A single-stream retry must truncate and replay from byte zero, even
    // when the last response supplied a validator.
    return ReadDecision::restart_zero;
}

// Python's per-worker exponential full jitter (0..min(30, .5*2^attempt)).
// Pass a uniform unit sample, rather than depending on a global RNG here.
// Progress resets the worker's failure count; MAX_ATTEMPTS remains six.
constexpr int max_attempts = 6;
inline int next_attempt(int previous, bool made_progress) {
    return made_progress ? 0
                         : std::min(max_attempts - 1, std::max(0, previous)) + 1;
}
inline double worker_backoff(int attempt, double unit_sample) {
    if (!std::isfinite(unit_sample)) unit_sample = 0;
    const double cap = std::min(30.0, std::ldexp(0.5,
                                                 std::clamp(attempt, 0, 6)));
    return cap * std::clamp(unit_sample, 0.0, 1.0);
}

// Retry-After supports seconds (including the Python client's decimal
// seconds) and RFC 9110 HTTP-date. Invalid/negative fields are ignored;
// neither a malicious header nor a huge attempt count can exceed the cap
// (60 seconds by default; the refusal path asks for a larger named cap).
template <typename Char>
double retry_delay(int attempt, double unit_sample,
                   std::basic_string_view<Char> retry_after,
                   std::chrono::sys_seconds now,
                   int retry_after_cap_seconds = 60) {
    double delay = worker_backoff(attempt, unit_sample);
    auto text = detail::trim(retry_after);
    if (text.empty()) return delay;
    double seconds = -1;
    if (auto date = parse_http_date(text)) {
        seconds = std::chrono::duration<double>(*date - now).count();
    } else {
        std::uint64_t whole = 0;
        std::size_t dot = text.find(Char('.'));
        if (dot == text.npos) dot = text.size();
        if (detail::unsigned_decimal(text.substr(0, dot), whole)) {
            seconds = double(whole);
            if (dot < text.size()) {
                if (dot + 1 == text.size()) seconds = -1;
                double factor = 0.1;
                for (std::size_t i = dot + 1; i < text.size(); ++i) {
                    if (!detail::digit(text[i])) { seconds = -1; break; }
                    seconds += double(text[i] - Char('0')) * factor;
                    factor *= 0.1;
                }
            }
        }
    }
    const double cap = double(retry_after_cap_seconds > 0
                                  ? retry_after_cap_seconds : 60);
    if (seconds >= 0) delay = std::max(delay, std::min(cap, seconds));
    return delay;
}

// Queue-level retry is separate from six per-worker attempts (Python
// DownloadEngine._on_transition): 30, 60, 120, 240, then 240 seconds.
inline double queue_backoff(int retries) {
    return 30.0 * double(1u << (retries <= 1 ? 0 : std::min(retries - 1, 3)));
}
} // namespace http_parity

#endif // MYDM_NATIVE_HTTP_PARITY_H
