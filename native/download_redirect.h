#pragma once

// Manual-redirect ranged fetch helper for the two native download paths
// (transfer_segment and the single-stream resume request in main.cpp).
//
// Why this exists: both paths send Range (and If-Range when a validator is
// saved). Letting WinHTTP follow a redirect automatically would replay that
// range against a different resource/origin and mix new bytes into a saved
// partial. This header therefore disables automatic redirects on every
// request and walks the redirect chain itself:
//
//   initial URL -> getaddrinfo + capture_parity::validate_public_target
//     (complete address set before any origin connection)
//   3xx + Location
//     -> checkpoint callback (caller flushes the partial + Store::checkpoint)
//     -> absolutize with capture_parity::resolve_redirect_target
//     -> getaddrinfo + capture_parity::validate_redirect_target
//        (public answers, https downgrade, hop budget)
//     -> http_parity::assess_download_redirect phase 1 (follow_reprobe)
//     -> caller reprobe callback for the target (total + validator)
//     -> http_parity::assess_download_redirect phase 2
//          preserve:   resume the sink at the checkpoint offset, sending
//                      Range+If-Range (decision.keep_range_if_range only)
//          restart_zero: reset callback (truncate + reset segments), adopt
//                      the reprobed total/validator, restart from the
//                      callback-supplied start with fresh 200 handling
//          reject:     distinct rejected outcome, zero bytes from that
//                      response are written
//
// Non-redirect responses are validated with http_parity::assess_response
// BEFORE any byte reaches the sink. A 200 answer to a ranged request follows
// assess_response exactly: one retry without If-Range for a strong saved
// ETag (no sleeping inside this helper), then restart_zero.
//
// Retryable statuses (408/425/429/5xx per http_parity::classify_http) are
// NOT retried or slept on here: the helper returns FetchOutcome::retryable
// with the raw Retry-After header (and a parsed-seconds convenience value)
// so the caller's existing backoff loop (worker_backoff / retry_delay in
// transfer_segment) owns all waiting. Transport failures return
// FetchOutcome::transport_error with the transport error preserved.
//
// This header knows nothing about Store/App/Row. Callers plug those in
// through the callbacks in DownloadFetchRequest (see the integration notes
// at the bottom of this file). That legacy request type is unchanged and
// remains the single-worker path.
//
// Transfer adapter (challenge wiring for main.cpp): ResetBarrier plus
// fetch_for_segment / fetch_for_single_stream below adapt FetchResult to
// caller outcomes (done/paused/error/retryable) and make a restart_zero
// reset safe with peer workers: the resetting worker bumps the barrier
// generation, peers notice at their next generation check (checked every
// read-loop iteration AND again immediately before the sink),
// discard any in-hand buffer, and leave fetch_download; only then -- when
// the in-flight count has dropped to the resetting worker alone -- does
// the adapter invoke the caller reset (truncate + segment reset). Peers
// then reload their segment row/validator from the store before retrying,
// so no callback can resurrect a pre-reset checkpoint offset. main.cpp uses
// this adapter for both single-stream and segmented transfers.
//
// TEST HOOK WARNING: allow_private_validation_skip skips local DNS/public-host
// validation for the initial URL and redirect targets (the local test fixture
// listens on 127.0.0.1). Production callers must leave it false.
// Production adapters set pinned_transport: after a per-URL direct-only route
// attestation, each attempt validates the complete DNS set and connects only
// to a selected literal via pinned_probe (original Host and TLS name).
//
// QUARANTINED LEGACY BRANCH: the unpinned hostname WinHTTP path
// (WinHttpConnect/WinHttpOpenRequest/WinHttpReadData) exists only for old
// harnesses. It is compiled only when MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY
// is defined (tests pass -D...); a production build compiles it out and
// fetch_download() rejects any request with pinned_transport=false as
// "unpinned_transport_not_permitted". Do not define the macro for a shipped
// binary.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <winhttp.h>

#include "capture_parity.h"
#include "download_proxy_policy.h"
#include "http_parity.h"
#include "pinned_probe.h"
#include "proxied_probe.h"

#include <atomic>
#include <chrono>
#include <cstring>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <limits>
#include <map>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace download_redirect {

enum class FetchOutcome {
    complete,          // final response accepted and fully read to the sink
    retryable,         // 408/425/429/5xx (or server_busy): caller backoff owns retry
    stopped,           // stop flag (or throttle callback) halted the read loop
    rejected,          // redirect policy rejected this hop; no bytes written for it
    protocol_error,    // response failed assess_response / short read / bad 3xx
    transport_error,   // socket/WinHTTP send/receive/connect failure
    restart_required,  // restart_zero was needed a second time; caller must
                       // abandon this attempt and restart the whole download
    callback_failed,   // checkpoint/reset/sink callback returned false
    bad_request,       // caller-supplied request was internally inconsistent
    reset_aborted      // ResetBarrier generation changed mid-fetch: this
                       // worker discarded its in-hand buffer WITHOUT sinking
                       // it and must retry from the post-reset checkpoint
                       // state (added for the transfer adapter; legacy
                       // callers that never set generation_check never see it)
};

inline const char* outcome_name(FetchOutcome outcome) {
    switch (outcome) {
    case FetchOutcome::complete: return "complete";
    case FetchOutcome::retryable: return "retryable";
    case FetchOutcome::stopped: return "stopped";
    case FetchOutcome::rejected: return "rejected";
    case FetchOutcome::protocol_error: return "protocol_error";
    case FetchOutcome::transport_error: return "transport_error";
    case FetchOutcome::restart_required: return "restart_required";
    case FetchOutcome::callback_failed: return "callback_failed";
    case FetchOutcome::bad_request: return "bad_request";
    case FetchOutcome::reset_aborted: return "reset_aborted";
    }
    return "protocol_error";
}

inline const char* range_decision_name(http_parity::RangeDecision decision) {
    switch (decision) {
    case http_parity::RangeDecision::accept: return "accept";
    case http_parity::RangeDecision::restart_zero: return "restart_zero";
    case http_parity::RangeDecision::restart_confirm: return "restart_confirm";
    case http_parity::RangeDecision::retry_without_if_range:
        return "retry_without_if_range";
    case http_parity::RangeDecision::range_416: return "range_416";
    case http_parity::RangeDecision::protocol_error: return "protocol_error";
    }
    return "protocol_error";
}

// ---------------------------------------------------------------------------
// ResetBarrier: quiesce-the-peers gate for a restart_zero reset.
//
// Hazard this solves: when one segment worker decides restart_zero, its
// reset callback truncates the shared partial and resets every persisted
// segment. A peer still streaming the OLD representation could sink one
// more buffer after that truncate, mixing old bytes into the new file.
//
// Protocol (atomics only; no store knowledge):
//   * Worker: token = barrier.enter_worker() (RAII WorkerGuard preferred).
//     The token snapshots the current generation and counts the worker
//     in-flight. Each read-loop iteration the worker calls is_current(token)
//     (fetch_for_segment wires this as generation_check).
//   * Resetting worker: begin_reset(token) claims the single reset slot
//     (compare-exchange) and bumps `generation`. Every other token is now
//     stale. A second worker that also wants restart_zero loses the claim
//     (kInvalidGeneration) and must abort to its retry path instead.
//   * wait_until_quiesced(token, ...): polls in_flight until only the
//     resetting worker remains counted (1 if its token is active, else 0).
//     Peers leave only after fetch_download returns, so every peer sink
//     has already completed by the time this succeeds. The caller then
//     runs its truncate/reset callback while reset_executing is set.
//   * finish_reset(token): re-stamps the resetting worker's token to the
//     new generation and releases the gate. New attempts entering now get
//     valid new-generation tokens and fetch the new representation.
//   * abort_reset(token): the reset did not run (stop/timeout/callback
//     failure). The generation stays bumped -- stale tokens stay stale and
//     their owners re-enter on their next attempt; nobody wrote anything
//     past the bumped generation, so retrying the old representation is
//     still safe.
//
// Workers between attempts must not enter while a reset is pending or
// executing: enter_worker() then yields an invalid-generation token that
// is_current() always rejects. fetch_for_segment additionally waits in
// wait_until_accepting() at entry (bounded, stop-aware) so peers do not
// hot-spin through their backoff loop during the (short) reset window.
// ---------------------------------------------------------------------------
class ResetBarrier {
public:
    static constexpr std::uint64_t kInvalidGeneration =
        std::numeric_limits<std::uint64_t>::max();

    struct WorkerToken {
        std::uint64_t generation = kInvalidGeneration;
        bool active = false;
    };

    // RAII in-flight count. Move-only; destruction (or leave()) decrements.
    struct WorkerGuard {
        ResetBarrier* barrier = nullptr;
        WorkerToken token{};
        WorkerGuard() = default;
        explicit WorkerGuard(ResetBarrier* owner) {
            if (owner) *this = owner->enter_worker();
        }
        WorkerGuard(const WorkerGuard&) = delete;
        WorkerGuard& operator=(const WorkerGuard&) = delete;
        WorkerGuard(WorkerGuard&& other) noexcept
            : barrier(other.barrier), token(other.token) {
            other.barrier = nullptr;
            other.token = WorkerToken{};
        }
        WorkerGuard& operator=(WorkerGuard&& other) noexcept {
            if (this != &other) {
                leave();
                barrier = other.barrier;
                token = other.token;
                other.barrier = nullptr;
                other.token = WorkerToken{};
            }
            return *this;
        }
        ~WorkerGuard() { leave(); }
        void leave() {
            if (barrier && token.active) {
                barrier->leave(token);
                token = WorkerToken{};
                barrier = nullptr;
            }
        }
        bool counted() const { return barrier != nullptr && token.active; }
    };

    WorkerGuard enter_worker() {
        WorkerGuard guard;
        guard.barrier = this;
        guard.token.active = true;
        in_flight_.fetch_add(1, std::memory_order_acq_rel);
        guard.token.generation = generation_.load(std::memory_order_acquire);
        if (reset_pending_.load(std::memory_order_acquire) ||
            reset_executing_.load(std::memory_order_acquire))
            guard.token.generation = kInvalidGeneration;
        return guard;
    }

    void leave(WorkerToken& token) {
        if (!token.active) return;
        token = WorkerToken{};
        in_flight_.fetch_sub(1, std::memory_order_acq_rel);
    }

    bool is_current(const WorkerToken& token) const {
        return token.active && token.generation != kInvalidGeneration &&
               token.generation == generation_.load(std::memory_order_acquire) &&
               !reset_pending_.load(std::memory_order_acquire) &&
               !reset_executing_.load(std::memory_order_acquire);
    }

    std::uint64_t generation() const {
        return generation_.load(std::memory_order_acquire);
    }
    std::size_t in_flight() const {
        return in_flight_.load(std::memory_order_acquire);
    }
    bool reset_pending() const {
        return reset_pending_.load(std::memory_order_acquire);
    }
    bool reset_executing() const {
        return reset_executing_.load(std::memory_order_acquire);
    }
    bool accepting_workers() const {
        return !reset_pending() && !reset_executing();
    }

    // Claim the single reset slot and bump the generation. Returns the new
    // generation, or kInvalidGeneration when another worker already owns
    // the reset (caller must abort to retry, not run its own reset).
    std::uint64_t begin_reset(WorkerToken& token) {
        (void)token;
        bool expected = false;
        if (!reset_owner_.compare_exchange_strong(
                expected, true, std::memory_order_acq_rel))
            return kInvalidGeneration;
        reset_pending_.store(true, std::memory_order_release);
        return generation_.fetch_add(1, std::memory_order_acq_rel) + 1;
    }

    bool quiesced_for(const WorkerToken& token) const {
        const std::size_t allowed = token.active ? std::size_t{1} : std::size_t{0};
        return in_flight() <= allowed;
    }

    // Poll until every peer has left (stop_pred/timeout may abandon the
    // reset; the caller must then abort_reset). On success the reset gate
    // is executing and the caller runs its truncate/reset action.
    bool wait_until_quiesced(
        const WorkerToken& token,
        const std::function<bool()>& stop_pred = nullptr,
        int timeout_ms = -1) {
        const auto deadline = timeout_ms >= 0
            ? std::chrono::steady_clock::now() +
                  std::chrono::milliseconds(timeout_ms)
            : std::chrono::steady_clock::time_point::max();
        while (!quiesced_for(token)) {
            if (stop_pred && stop_pred()) return false;
            if (std::chrono::steady_clock::now() >= deadline) return false;
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        reset_executing_.store(true, std::memory_order_release);
        return true;
    }

    bool wait_until_accepting(const std::function<bool()>& stop_pred = nullptr,
                              int timeout_ms = -1) {
        const auto deadline = timeout_ms >= 0
            ? std::chrono::steady_clock::now() +
                  std::chrono::milliseconds(timeout_ms)
            : std::chrono::steady_clock::time_point::max();
        while (!accepting_workers()) {
            if (stop_pred && stop_pred()) return false;
            if (std::chrono::steady_clock::now() >= deadline) return false;
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        return true;
    }

    // The caller's truncate/reset has completed: release the gate and let
    // the resetting worker keep streaming under the new generation.
    void finish_reset(WorkerToken& token) {
        if (token.active)
            token.generation = generation_.load(std::memory_order_acquire);
        reset_executing_.store(false, std::memory_order_release);
        reset_pending_.store(false, std::memory_order_release);
        reset_owner_.store(false, std::memory_order_release);
    }

    // Reset did not run. Generation stays bumped (all peer tokens stale);
    // the resetting worker re-enters fresh on its next attempt.
    void abort_reset(WorkerToken& token) {
        token.generation = kInvalidGeneration;
        reset_executing_.store(false, std::memory_order_release);
        reset_pending_.store(false, std::memory_order_release);
        reset_owner_.store(false, std::memory_order_release);
    }

    // Convenience: claim + quiesce + action + finish/abort in one call.
    // Returns true only when action ran to completion quiesced.
    bool run_reset(WorkerToken& token, const std::function<bool()>& action,
                   const std::function<bool()>& stop_pred = nullptr,
                   int timeout_ms = -1) {
        if (begin_reset(token) == kInvalidGeneration) return false;
        if (!wait_until_quiesced(token, stop_pred, timeout_ms)) {
            abort_reset(token);
            return false;
        }
        const bool ok = action && action();
        if (ok)
            finish_reset(token);
        else
            abort_reset(token);
        return ok;
    }

private:
    std::atomic<std::uint64_t> generation_{0};
    std::atomic<std::size_t> in_flight_{0};
    std::atomic<bool> reset_owner_{false};
    std::atomic<bool> reset_pending_{false};
    std::atomic<bool> reset_executing_{false};
};

// Caller-supplied reprobe of a redirect target (main.cpp passes a wrapper
// around probe_segment_source). ok=false must be reported honestly when the
// target cannot be probed as a ranged source; the helper then rejects the
// hop rather than guess.
struct ReprobeResult {
    bool ok = false;
    std::uint64_t total = 0; // zero = unknown
    std::wstring validator;  // selected validator value (ETag or date)
    int http_status = 0;
    // Raw Retry-After when the reprobe was refused by a transient status
    // (429/503); propagated to the caller's backoff.
    std::wstring retry_after;
};

struct DownloadFetchRequest {
    std::wstring url;
    // A segment owns only its interval, even when it begins at zero.
    // Standalone range downloads may restart as full downloads instead.
    bool preserve_segment_bounds = false;
    // Ranged state of the FIRST request. has_saved_bytes must include bytes
    // held by OTHER segments too (see http_parity.h): the no-saved-bytes
    // redirect branch is only safe when nothing anywhere is committed.
    http_parity::RangeRequest range{};
    std::wstring saved_validator; // row.validator-shaped selected value
    bool ignore_last_modified = false; // S8: date-only changes keep bytes
    // Part 4: unstable host validator. Range stays, If-Range is omitted.
    bool suppress_if_range = false;
    // Captured headers to replay, already caller-filtered. Range / If-Range /
    // Host / Content-Length / Transfer-Encoding / Connection /
    // Proxy-Authorization entries are dropped defensively, as are entries
    // with CR/LF/NUL or a non-token name. The list is treated as captured
    // state: it is dropped entirely on the first cross-origin hop.
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    std::wstring user_agent = L"MyDM Native/0.1";
    DWORD access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    // Called on every fresh session right after WinHttpOpen (proxy policy).
    // Return false to abort this attempt as a transport error.
    std::function<bool(HINTERNET session)> configure_session;
    // Optional preview gate, called for EACH URL after session configuration
    // and before WinHttpConnect. False refuses; never falls back to another
    // transport. Production download callers install the Windows adapter.
    std::function<bool(HINTERNET session, const std::wstring& url)> proxy_route_direct;
    // Preferred complete route (direct, named proxy or unsupported). When set,
    // it supersedes proxy_route_direct. A named proxy uses the separate
    // proxied transport (CONNECT + origin TLS), never the direct pinned dialer.
    std::function<download_proxy_policy::RoutePlan(HINTERNET session,
                                                   const std::wstring& url)>
        proxy_route;
    // Production adapter uses literal-only socket/Schannel transport. Legacy
    // harnesses may opt out explicitly; this flag is never changed on error.
    bool pinned_transport = false;
    const std::atomic<bool>* stop = nullptr;
    // Additive (transfer adapter): ResetBarrier generation check. When set,
    // fetch_download invokes it at the top of every outer iteration and
    // every read-loop iteration, and once more after WinHttpReadData
    // returns, before the sink. False aborts as FetchOutcome::reset_aborted
    // and the in-hand buffer is discarded unwritten. Empty (the default for
    // all pre-adapter callers) preserves the legacy behaviour exactly.
    std::function<bool()> generation_check;
    // Optional rate-limit hook: called before each read with the wanted
    // byte count; false means "stopped" (main.cpp plugs limiter.acquire).
    std::function<bool(std::size_t wanted)> acquire;
    // Pinned single-stream only: an accepted full response replaces the
    // previous representation. Prepare its file and identity before writing.
    std::function<bool(std::uint64_t, const std::wstring&)> begin_full;
    // Sink: write `size` bytes at absolute file `offset`. Mutually exclusive
    // with file_sink; the callback wins when both are set. The callback owns
    // advancing the caller's committed offset (part.current / done) and any
    // progress accounting, exactly like the existing WriteFile loops.
    std::function<bool(const void* data, std::size_t size,
                       std::uint64_t offset)> sink;
    FILE* file_sink = nullptr; // used only when sink is empty
    // Flush signal on every redirect hop, with the checkpoint offset.
    // main.cpp: FlushFileBuffers + Store::checkpoint(id, index, current).
    std::function<bool(std::uint64_t checkpoint_offset)> checkpoint;
    // restart_zero signal. Must truncate the partial and reset persisted
    // segment offsets, then set new_start to the file offset the fresh
    // request should start from (0 for single-stream; the segment start for
    // a segmented restart). Returning false aborts as callback_failed.
    std::function<bool(std::uint64_t& new_start)> reset;
    // Only the redirect decision that actually caused this reset may
    // supply a hint. A later response can describe a different resource.
    std::function<bool(std::uint64_t&, const ReprobeResult*)> reset_with_probe;
    // Target reprobe for ranged redirects (see ReprobeResult).
    std::function<ReprobeResult(const std::wstring& url)> reprobe;
    std::size_t max_hops = http_parity::kMaxDownloadRedirectHops;
    // TEST HOOK ONLY: skip local DNS/public-host validation for the initial
    // URL and redirect targets (local 127.0.0.1 fixtures). Never set in production.
    bool allow_private_validation_skip = false;
    // Trusted job provenance only: a user-entered download may target a
    // private/LAN address, unlike a browser-captured job. Still validate
    // scheme, every DNS answer, literal/address consistency and redirect
    // downgrade/limits. This is NOT the fixture bypass above and does not
    // authorize private hosts for browser-captured jobs.
    bool allow_private_manual = false;
    // TEST HOOK ONLY: inject complete DNS answers for deterministic policy
    // tests. Production callers must leave this empty (real getaddrinfo).
    std::function<std::vector<std::string>(const std::string&, unsigned)>
        resolve_host_for_testing;
    int timeout_resolve_ms = 5000;
    int timeout_connect_ms = 5000;
    int timeout_send_ms = 5000;
    int timeout_receive_ms = 15000;
};

struct FetchResult {
    FetchOutcome outcome = FetchOutcome::protocol_error;
    http_parity::HttpDisposition disposition = http_parity::HttpDisposition::fatal;
    int http_status = 0;
    // Bytes written to the sink by the FINAL accepted response. Bytes from a
    // response that was later discarded by a reset are not counted (the
    // reset callback truncates them away).
    std::uint64_t bytes_written = 0;
    std::uint64_t sink_offset = 0; // next absolute offset after this fetch
    std::uint64_t total = 0;       // known total (Content-Range / length / reprobe)
    std::wstring validator;        // live selected validator observed, if any
    std::wstring final_url;
    std::size_t redirect_count = 0;
    std::string reject_reason; // machine string; empty on complete
    http_parity::DownloadRedirectReason redirect_reason =
        http_parity::DownloadRedirectReason::none;
    capture_parity::NetworkReject network_reject = capture_parity::NetworkReject::none;
    http_parity::RangeDecision range_decision = http_parity::RangeDecision::protocol_error;
    std::wstring retry_after;       // raw header, for http_parity::retry_delay
    double retry_after_seconds = 0; // parsed/capped convenience (0 = absent)
    // 401 challenge ("Basic realm=..."): decides whether a 401 is an
    // answerable login (AUTH_REQUIRED) or a refusal (expired vs busy).
    std::wstring auth_challenge;
    unsigned long win32_error = 0;
    std::size_t checkpoint_count = 0;
    std::size_t reset_count = 0;
    std::size_t reprobe_count = 0;
    // True when a hop ran over the separate named-proxy transport. The origin
    // was then resolved by the proxy, not pinned by this client.
    bool proxied_transport = false;
};

inline const char* fetch_outcome_name(FetchOutcome outcome) {
    return outcome_name(outcome);
}

// Convenience sink over a FILE*: seeks to `offset` and writes. Exposed so
// callers that do not need a custom sink can pass DownloadFetchRequest::
// file_sink semantics explicitly through the sink callback if preferred.
inline bool file_sink_write(FILE* file, const void* data, std::size_t size,
                            std::uint64_t offset) {
    if (!file) return false;
    if (_fseeki64(file, static_cast<__int64>(offset), SEEK_SET) != 0) return false;
    return size == 0 || std::fwrite(data, 1, size, file) == size;
}

// ---------------------------------------------------------------------------
// Transfer adapter: FetchResult -> caller segment outcome, plus the
// specialised callback bundles for transfer_segment (segmented) and the
// single-stream resume request. Implementations (fetch_for_segment /
// fetch_for_single_stream) are defined after fetch_download below.
// ---------------------------------------------------------------------------

// Caller-level outcome, named for the two main.cpp loops that consume it:
// transfer_segment's AttemptOutcome and run_download_once's finish path.
enum class CallerOutcome {
    done,      // slice/file complete
    paused,    // stop flag: caller checkpoints and reports paused
    error,     // fatal for this attempt/job (see TransferOutcome::reason)
    retryable  // caller backoff owns the retry (Retry-After surfaced)
};

inline const char* caller_outcome_name(CallerOutcome outcome) {
    switch (outcome) {
    case CallerOutcome::done: return "done";
    case CallerOutcome::paused: return "paused";
    case CallerOutcome::error: return "error";
    case CallerOutcome::retryable: return "retryable";
    }
    return "error";
}

using SegmentOutcome = CallerOutcome;
using SingleStreamOutcome = CallerOutcome;

inline CallerOutcome map_fetch_outcome(FetchOutcome outcome) {
    switch (outcome) {
    case FetchOutcome::complete: return CallerOutcome::done;
    case FetchOutcome::stopped: return CallerOutcome::paused;
    case FetchOutcome::retryable: return CallerOutcome::retryable;
    // Transport failures already loop through the existing backoff in both
    // main.cpp paths; the attempts-without-progress cap still applies.
    case FetchOutcome::transport_error: return CallerOutcome::retryable;
    // A barrier-aborted peer retries, but only after reloading its segment
    // (and row validator/total) from the store -- see map_fetch_result.
    case FetchOutcome::reset_aborted: return CallerOutcome::retryable;
    case FetchOutcome::rejected:
    case FetchOutcome::protocol_error:
    case FetchOutcome::restart_required:
    case FetchOutcome::callback_failed:
    case FetchOutcome::bad_request:
        return CallerOutcome::error;
    }
    return CallerOutcome::error;
}

struct TransferOutcome {
    CallerOutcome outcome = CallerOutcome::error;
    FetchOutcome fetch_outcome = FetchOutcome::protocol_error;
    FetchResult fetch{};
    // Retry-After surfaced verbatim (+ parsed seconds) for retryable
    // outcomes, copied from the fetch result for http_parity::retry_delay.
    std::wstring retry_after;
    double retry_after_seconds = 0;
    std::string reason; // machine string (fetch reject_reason)
    // True when a ResetBarrier reset by a peer (or a lost reset claim in
    // this worker) aborted this fetch. The caller MUST reload its segment
    // (and, for segmented jobs, the row validator/size) from the store
    // before checkpointing or retrying: its in-memory current/validator
    // describe the pre-reset representation, and checkpointing them would
    // resurrect offsets the reset just cleared.
    bool was_reset_aborted = false;
    bool reload_segment = false;
    bool reload_row_state = false;
    // Reset to the checkpoint state and back off (retryable/paused paths).
    // False on the reset-aborted path until the reload above has happened;
    // the splice then checkpoints the reloaded (post-reset) offset.
    bool checkpoint_before_retry = false;
    bool reset_claim_lost = false; // another worker owned the reset
    bool reset_executed = false;   // this worker ran the gated reset
    std::uint64_t barrier_generation = 0;
};

using SegmentTransferOutcome = TransferOutcome;
using SingleStreamTransferOutcome = TransferOutcome;

inline TransferOutcome map_fetch_result(const FetchResult& fetch) {
    TransferOutcome out;
    out.fetch = fetch;
    out.fetch_outcome = fetch.outcome;
    out.outcome = map_fetch_outcome(fetch.outcome);
    out.retry_after = fetch.retry_after;
    out.retry_after_seconds = fetch.retry_after_seconds;
    out.reason = fetch.reject_reason;
    switch (fetch.outcome) {
    case FetchOutcome::retryable:
    case FetchOutcome::transport_error:
        out.checkpoint_before_retry = true;
        break;
    case FetchOutcome::stopped:
        out.checkpoint_before_retry = true; // paused path checkpoints first
        break;
    case FetchOutcome::reset_aborted:
        out.was_reset_aborted = true;
        out.reload_segment = true;
        out.reload_row_state = true;
        out.checkpoint_before_retry = false; // reload first, then checkpoint
        break;
    case FetchOutcome::restart_required:
        out.reload_row_state = true;
        break;
    default:
        break;
    }
    return out;
}

// Callback bundle specialised for a segmented transfer (and, via the
// single-stream request below, for the one-worker resume path).
//   sink:       SetFilePointerEx(handle, offset) + WriteFile, then advance
//               the caller's part.current / progress counter (existing
//               transfer_segment sink semantics).
//   checkpoint: FlushFileBuffers(handle) + the store checkpoint call for
//               (job id, segment index, offset). Supplied by the caller as
//               a std::function -- this header never calls the store.
//               Invoked on every redirect hop, and by the caller after
//               fetch returns on the paused/retryable paths. The adapter
//               refuses to invoke it with a stale generation.
//   reset:      truncate the shared partial to the new representation and
//               reset persisted segment offsets; set new_start. Runs ONLY
//               after the barrier reports quiesced (see fetch_for_segment).
//   reset_ex:   preferred form of reset; also receives the reprobe hint
//               (new total/validator) that triggered restart_zero, so the
//               caller can persist the new validator/size in the same
//               store transaction as the segment reset. Empty hint when
//               restart_zero came from a 200 answer instead of a reprobe.
//               Wins over reset when both are set.
//   reprobe:    target reprobe (see ReprobeResult); the decision passes
//               its own result directly to reset_ex.
//   acquire:    rate limiter hook (main.cpp limiter.acquire).
struct TransferCallbacks {
    std::function<bool(std::uint64_t, const std::wstring&)> begin_full;
    // For segment workers, flush terminal progress before leaving the
    // reset barrier. No detached worker may publish an old cursor.
    std::function<bool()> finish_segment;
    std::function<bool(const void* data, std::size_t size,
                       std::uint64_t offset)> sink;
    std::function<bool(std::uint64_t checkpoint_offset)> checkpoint;
    std::function<bool(std::uint64_t& new_start)> reset;
    std::function<bool(std::uint64_t& new_start,
                       const ReprobeResult& reprobe_hint,
                       bool have_reprobe_hint)> reset_ex;
    std::function<ReprobeResult(const std::wstring& url)> reprobe;
    std::function<bool(HINTERNET session)> configure_session;
    std::function<bool(HINTERNET session, const std::wstring& url)> proxy_route_direct;
    std::function<download_proxy_policy::RoutePlan(HINTERNET session,
                                                   const std::wstring& url)>
        proxy_route;
    std::function<bool(std::size_t wanted)> acquire;
    const std::atomic<bool>* stop = nullptr;
};

using SegmentTransferCallbacks = TransferCallbacks;
using SingleStreamTransferCallbacks = TransferCallbacks;

struct SegmentTransferRequest {
    std::wstring url;
    std::uint64_t segment_start = 0;
    std::uint64_t segment_current = 0; // part.current at attempt start
    std::optional<std::uint64_t> segment_end; // inclusive; nullopt = open
    std::uint64_t known_total = 0;            // row.size (0 = unknown)
    bool has_saved_bytes = true; // other segments may hold committed bytes
    std::wstring saved_validator;
    bool ignore_last_modified = false; // S8: date-only changes keep bytes
    bool suppress_if_range = false; // Part 4: unstable host validator
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    std::wstring user_agent = L"MyDM Native/0.1";
    DWORD access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    bool pinned_transport = false;
    // Null barrier = legacy single-worker semantics (reset callback runs
    // ungated, exactly as fetch_download has always behaved). Segmented
    // production wiring MUST supply the per-job barrier shared by workers.
    ResetBarrier* barrier = nullptr;
    // Generation captured by the caller BEFORE reading its segment/row
    // snapshot for this attempt (barrier->generation() first, then the
    // store read). If it no longer matches at adapter entry, the snapshot
    // predates a peer reset and the adapter returns reset_aborted without
    // fetching, so the caller rebuilds from post-reset state. The default
    // (kInvalidGeneration) skips this check -- segmented wiring must set it.
    std::uint64_t expected_barrier_generation = ResetBarrier::kInvalidGeneration;
    // Bound for quiesce / wait-for-accepting polls (peers blocked in a read
    // surface within one receive timeout). -1 waits until stop.
    int barrier_timeout_ms = 60000;
    bool allow_private_validation_skip = false; // TEST HOOK ONLY
    bool allow_private_manual = false; // trusted user-initiated provenance
    std::size_t max_hops = http_parity::kMaxDownloadRedirectHops;
    int timeout_resolve_ms = 5000;
    int timeout_connect_ms = 5000;
    int timeout_send_ms = 5000;
    int timeout_receive_ms = 15000;
    TransferCallbacks callbacks;
};

struct SingleStreamTransferRequest {
    std::wstring url;
    std::uint64_t done_offset = 0; // saved bytes in the partial file
    std::uint64_t known_total = 0; // row.size (0 = unknown)
    bool has_saved_bytes = false;  // defaults to done_offset > 0 in caller
    std::wstring saved_validator;
    bool ignore_last_modified = false; // S8: date-only changes keep bytes
    bool suppress_if_range = false; // Part 4: unstable host validator
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    std::wstring user_agent = L"MyDM Native/0.1";
    DWORD access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    bool pinned_transport = false;
    // Optional: a one-worker barrier still makes the reset protocol (and
    // its generation checks) identical to the segmented path. Null keeps
    // legacy behaviour.
    ResetBarrier* barrier = nullptr;
    std::uint64_t expected_barrier_generation = ResetBarrier::kInvalidGeneration;
    int barrier_timeout_ms = 60000;
    bool allow_private_validation_skip = false; // TEST HOOK ONLY
    bool allow_private_manual = false; // trusted user-initiated provenance
    std::size_t max_hops = http_parity::kMaxDownloadRedirectHops;
    int timeout_resolve_ms = 5000;
    int timeout_connect_ms = 5000;
    int timeout_send_ms = 5000;
    int timeout_receive_ms = 15000;
    TransferCallbacks callbacks;
    // Single-stream checkpoint: flush + persist (downloading, offset,
    // total). Reuses callbacks.checkpoint; callbacks.reset truncates the
    // partial (seek 0 + SetEndOfFile) and zeroes the caller's done/total.
};

namespace detail {

inline std::string narrow(const std::wstring& text) {
    if (text.empty()) return {};
    int needed = WideCharToMultiByte(CP_UTF8, 0, text.c_str(), int(text.size()),
                                     nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return {};
    std::string out(size_t(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, text.c_str(), int(text.size()), out.data(),
                        needed, nullptr, nullptr);
    return out;
}

inline std::wstring wide(const std::string& text) {
    if (text.empty()) return {};
    int needed = MultiByteToWideChar(CP_UTF8, 0, text.c_str(), int(text.size()),
                                     nullptr, 0);
    if (needed <= 0) return {};
    std::wstring out(size_t(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text.c_str(), int(text.size()), out.data(),
                        needed);
    return out;
}

inline std::wstring ascii_lower(std::wstring text) {
    for (wchar_t& c : text)
        if (c >= L'A' && c <= L'Z') c = wchar_t(c - L'A' + L'a');
    return text;
}

inline bool droppable_header(const std::wstring& name) {
    std::wstring key = ascii_lower(name);
    // Framing and hop-by-hop fields are never replayed from a capture: the
    // transport generates its own. Range/If-Range stay listed because probes
    // generate their own range too.
    return key == L"range" || key == L"if-range" || key == L"host" ||
           key == L"content-length" || key == L"transfer-encoding" ||
           key == L"connection" || key == L"proxy-authorization" ||
           key == L"expect" || key == L"te" || key == L"trailer" ||
           key == L"keep-alive" || key == L"upgrade";
}

inline bool header_token_ok(const std::wstring& name, const std::wstring& value) {
    if (name.empty() || name.size() > 128 || value.size() > 8192) return false;
    for (wchar_t c : name) {
        bool ok = (c >= L'a' && c <= L'z') || (c >= L'A' && c <= L'Z') ||
                  (c >= L'0' && c <= L'9') || c == L'-' || c == L'_' ||
                  c == L'.';
        if (!ok) return false;
    }
    for (wchar_t c : value)
        if (c == L'\r' || c == L'\n' || c == L'\0') return false;
    return true;
}

struct InternetHandle {
    HINTERNET h = nullptr;
    ~InternetHandle() { if (h) WinHttpCloseHandle(h); }
    InternetHandle() = default;
    InternetHandle(const InternetHandle&) = delete;
    InternetHandle& operator=(const InternetHandle&) = delete;
};

inline std::wstring query_header_code(HINTERNET request, DWORD kind) {
    DWORD bytes = 0;
    WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX, nullptr,
                        &bytes, WINHTTP_NO_HEADER_INDEX);
    if (!bytes || bytes > 16384) return L"";
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(request, kind, WINHTTP_HEADER_NAME_BY_INDEX,
                             value.data(), &bytes, WINHTTP_NO_HEADER_INDEX))
        return L"";
    value.resize(wcslen(value.c_str()));
    return value;
}

inline std::wstring query_header_name(HINTERNET request, const wchar_t* name) {
    DWORD bytes = 0;
    WinHttpQueryHeaders(request, WINHTTP_QUERY_CUSTOM, const_cast<LPWSTR>(name),
                        nullptr, &bytes, WINHTTP_NO_HEADER_INDEX);
    if (!bytes || bytes > 16384) return L"";
    std::wstring value(bytes / sizeof(wchar_t), L'\0');
    if (!WinHttpQueryHeaders(request, WINHTTP_QUERY_CUSTOM,
                             const_cast<LPWSTR>(name), value.data(), &bytes,
                             WINHTTP_NO_HEADER_INDEX))
        return L"";
    value.resize(wcslen(value.c_str()));
    return value;
}

inline void ensure_winsock() {
    static std::once_flag once;
    std::call_once(once, [] {
        WSADATA data{};
        WSAStartup(MAKEWORD(2, 2), &data);
    });
}

// Complete getaddrinfo answer for host:port as numeric strings.
inline std::vector<std::string> resolve_host(const std::string& host,
                                              unsigned port) {
    ensure_winsock();
    addrinfo hints{};
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_family = AF_UNSPEC;
    addrinfo* answer = nullptr;
    std::string service = std::to_string(port);
    if (getaddrinfo(host.c_str(), service.c_str(), &hints, &answer) != 0 ||
        !answer)
        return {};
    std::vector<std::string> out;
    for (addrinfo* item = answer; item; item = item->ai_next) {
        char text[NI_MAXHOST]{};
        if (::getnameinfo(item->ai_addr, DWORD(item->ai_addrlen), text,
                          NI_MAXHOST, nullptr, 0, NI_NUMERICHOST) != 0 ||
            !text[0]) {
            // Never validate only a subset of the resolver's answer set.
            freeaddrinfo(answer);
            return {};
        }
        out.emplace_back(text);
    }
    freeaddrinfo(answer);
    return out;
}

inline capture_parity::NetworkReject validate_manual_target(
        const std::string& url, const std::vector<std::string>& addresses) {
    using capture_parity::NetworkReject;
    NetworkReject scheme = capture_parity::target_scheme_reject(url);
    if (scheme != NetworkReject::none) return scheme;
    capture_parity::Url parsed;
    if (!capture_parity::parse_url(url, parsed)) return NetworkReject::invalid_url;
    if (capture_parity::is_alternate_numeric_host(parsed.host))
        return NetworkReject::alternate_numeric_host;
    if (addresses.empty()) return NetworkReject::empty_dns;
    bool literal = parsed.host.find(':') != std::string::npos ||
                   capture_parity::looks_like_numeric_host(parsed.host);
    bool matched = !literal;
    ensure_winsock();
    for (const std::string& raw : addresses) {
        const std::string address = capture_parity::lower(capture_parity::trim(raw));
        IN6_ADDR resolved6{}, host6{};
        const bool ipv6 = InetPtonA(AF_INET6, address.c_str(), &resolved6) == 1;
        if (!capture_parity::canonical_ipv4(address) && !ipv6)
            return NetworkReject::invalid_dns_address;
        if (literal && address == parsed.host) matched = true;
        if (literal && ipv6 &&
            InetPtonA(AF_INET6, parsed.host.c_str(), &host6) == 1 &&
            std::memcmp(&resolved6, &host6, sizeof(host6)) == 0)
            matched = true;
    }
    return matched ? NetworkReject::none : NetworkReject::dns_address_mismatch;
}

inline bool is_redirect_status(int status) {
    return status == 301 || status == 302 || status == 303 || status == 307 ||
           status == 308;
}

} // namespace detail

inline FetchResult fetch_download(const DownloadFetchRequest& request) {
    FetchResult result;
    result.final_url = request.url;

    auto finish = [&](FetchOutcome outcome, const std::string& reason) {
        result.outcome = outcome;
        if (!reason.empty()) result.reject_reason = reason;
        result.disposition = http_parity::classify_http(result.http_status);
        return result;
    };

    const bool has_sink = bool(request.sink) || request.file_sink != nullptr;
    capture_parity::Url initial;
    if (!has_sink || request.url.empty() ||
        !capture_parity::parse_url(detail::narrow(request.url), initial) ||
        (request.range.end && *request.range.end < request.range.start) ||
        (!request.range.ranged && request.range.start != 0) ||
        (request.range.ranged && request.range.known_total &&
         request.range.start >= request.range.known_total)) {
        result.sink_offset = request.range.ranged ? request.range.start : 0;
        return finish(FetchOutcome::bad_request, "bad_request");
    }

#ifndef MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY
    // Fail closed for an accidental unpinned caller: the legacy hostname
    // WinHTTP branch below is not even compiled into this binary.
    if (!request.pinned_transport) {
        result.sink_offset = request.range.ranged ? request.range.start : 0;
        return finish(FetchOutcome::rejected,
                      "unpinned_transport_not_permitted");
    }
#endif

    http_parity::RangeRequest effective = request.range;

    effective.ignore_last_modified = request.ignore_last_modified;
    http_parity::Validator<wchar_t> saved =
        http_parity::saved_validator(std::wstring_view(request.saved_validator));
    std::wstring current_url = request.url;
    std::uint64_t write_offset = effective.ranged ? effective.start : 0;
    bool include_range = effective.ranged;
    bool include_if_range = effective.ranged && !request.suppress_if_range &&
        http_parity::send_if_range(saved, request.ignore_last_modified);
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    for (const auto& [name, value] : request.headers) {
        if (detail::droppable_header(name) ||
            !detail::header_token_ok(name, value))
            continue;
        headers.emplace_back(name, value);
    }
    // The captured Referer (full page URL) is the source for the reduced
    // origin-only Referer sent across origins. Snapshot it before any hop
    // rewrites the list; no captured Referer means no Referer on that hop.
    std::wstring original_page_referer;
    for (const auto& [name, value] : headers) {
        if (detail::ascii_lower(name) == L"referer") {
            original_page_referer = value;
            break;
        }
    }

    bool reset_used = false;
    bool retry_without_used = false;
    int range_200_retries = 0;
    const std::size_t iteration_budget = request.max_hops + 12;
    auto resolve_addresses = [&](const std::string& host, unsigned port) {
        return request.resolve_host_for_testing
            ? request.resolve_host_for_testing(host, port)
            : detail::resolve_host(host, port);
    };
    // One per-URL route decision. When no route callback is installed the
    // legacy direct-only behaviour is preserved (a missing callback is not
    // permission to connect).
    auto route_for = [&](HINTERNET session, const std::wstring& url) {
        download_proxy_policy::RoutePlan route;
        if (request.proxy_route)
            return download_proxy_policy::for_job(
                request.proxy_route(session, url), detail::narrow(url),
                request.allow_private_manual);
        if (request.proxy_route_direct) {
            if (request.proxy_route_direct(session, url))
                route.kind = download_proxy_policy::RoutePlan::Kind::direct;
            return route;
        }
        // No gate installed: only the quarantined legacy harness branch may
        // proceed, and that branch has its own explicit checks.
        if (!request.pinned_transport)
            route.kind = download_proxy_policy::RoutePlan::Kind::direct;
        return route;
    };

    // Returns 1 on success (new_start set), 0 on callback failure, -1 when a
    // restart is required but no reset is allowed/possible a second time.
    auto perform_reset = [&](std::uint64_t& new_start,
                             const ReprobeResult* probe = nullptr) -> int {
        if (reset_used) return -1;
        const bool any_saved = effective.has_saved_bytes || write_offset > 0;
        if (!request.reset && !request.reset_with_probe) {
            if (any_saved) return -1;
            reset_used = true;
            ++result.reset_count;
            new_start = 0;
            return 1;
        }
        new_start = 0;
        if (request.reset_with_probe) {
            if (!request.reset_with_probe(new_start, probe)) return 0;
        } else if (!request.reset(new_start)) return 0;
        reset_used = true;
        ++result.reset_count;
        return 1;
    };

    for (std::size_t iteration = 0; iteration < iteration_budget; ++iteration) {
        if (request.stop && request.stop->load()) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::stopped, "stopped");
        }
        if (request.generation_check && !request.generation_check()) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::reset_aborted, "reset_aborted");
        }
        // Validate the first URL before WinHttpOpen/WinHttpConnect, including
        // every DNS answer. Redirect targets are checked before the next
        // iteration below. The legacy branch is hostname-based; the pinned
        // branch validates fresh answers after its direct-only route gate.
        if (iteration == 0 && !request.pinned_transport &&
            !request.allow_private_validation_skip) {
            capture_parity::NetworkReject verdict =
                request.allow_private_manual
                    ? detail::validate_manual_target(
                          detail::narrow(current_url),
                          resolve_addresses(initial.host, initial.port))
                    : capture_parity::validate_public_target(
                          detail::narrow(current_url),
                          resolve_addresses(initial.host, initial.port));
            if (verdict != capture_parity::NetworkReject::none) {
                result.network_reject = verdict;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected,
                              capture_parity::network_reject_name(verdict));
            }
        }
        URL_COMPONENTS parsed{};
        parsed.dwStructSize = sizeof(parsed);
        parsed.dwHostNameLength = DWORD(-1);
        parsed.dwUrlPathLength = DWORD(-1);
        parsed.dwExtraInfoLength = DWORD(-1);
        if (!WinHttpCrackUrl(current_url.c_str(), DWORD(current_url.size()), 0,
                             &parsed)) {
            result.win32_error = GetLastError();
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "transport_error");
        }
        std::wstring host(parsed.lpszHostName, parsed.dwHostNameLength);
        std::wstring path = parsed.dwUrlPathLength
            ? std::wstring(parsed.lpszUrlPath, parsed.dwUrlPathLength)
            : L"/";
        if (parsed.dwExtraInfoLength)
            path.append(parsed.lpszExtraInfo, parsed.dwExtraInfoLength);

        detail::InternetHandle session;
        session.h = WinHttpOpen(
            request.user_agent.empty() ? L"MyDM Native/0.1"
                                       : request.user_agent.c_str(),
            request.access_type, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS,
            0);
        if (!session.h) {
            result.win32_error = GetLastError();
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "transport_error");
        }
        if (request.configure_session && !request.configure_session(session.h)) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "configure_session_failed");
        }
        const download_proxy_policy::RoutePlan route =
            route_for(session.h, current_url);
        if (route.kind == download_proxy_policy::RoutePlan::Kind::unsupported) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::rejected, "unsupported_proxy_route");
        }
        WinHttpSetTimeouts(session.h, request.timeout_resolve_ms,
                           request.timeout_connect_ms, request.timeout_send_ms,
                           request.timeout_receive_ms);
        std::map<std::string, std::string> pinned_headers;
        bool pinned_body_accepted = false;
        bool pinned_body_started = false;
        bool begin_full_failed = false;
        FetchOutcome pinned_callback_outcome = FetchOutcome::callback_failed;
        std::string pinned_callback_reason;
        std::uint64_t pinned_expected_end = 0;
        bool pinned_has_end = false;
        std::uint64_t pinned_written = 0;
        const std::uint64_t response_start_offset = write_offset;
        pinned_probe::Result pinned_result;
        detail::InternetHandle connection;
        detail::InternetHandle http_request;
        int status = 0;
#ifdef MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY
        if (!request.pinned_transport) {
        connection.h = WinHttpConnect(session.h, host.c_str(), parsed.nPort, 0);
        if (connection.h) {
            http_request.h = WinHttpOpenRequest(
                connection.h, L"GET", path.c_str(), nullptr, WINHTTP_NO_REFERER,
                WINHTTP_DEFAULT_ACCEPT_TYPES,
                parsed.nScheme == INTERNET_SCHEME_HTTPS ? WINHTTP_FLAG_SECURE : 0);
        }
        if (!http_request.h) {
            result.win32_error = GetLastError();
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "transport_error");
        }
        DWORD disabled = WINHTTP_DISABLE_REDIRECTS; // always, every request
        if (!WinHttpSetOption(http_request.h, WINHTTP_OPTION_DISABLE_FEATURE,
                              &disabled, sizeof(disabled))) {
            result.win32_error = GetLastError();
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "transport_error");
        }
        bool headers_ok = true;
        for (const auto& [name, value] : headers) {
            std::wstring line = name + L": " + value;
            if (!WinHttpAddRequestHeaders(http_request.h, line.c_str(), DWORD(-1),
                                          WINHTTP_ADDREQ_FLAG_ADD |
                                              WINHTTP_ADDREQ_FLAG_REPLACE)) {
                headers_ok = false;
                break;
            }
        }
        if (headers_ok && include_range) {
            std::wstring line = L"Range: bytes=" + std::to_wstring(effective.start) +
                                L"-" +
                                (effective.end ? std::to_wstring(*effective.end)
                                               : std::wstring{});
            if (!WinHttpAddRequestHeaders(http_request.h, line.c_str(), DWORD(-1),
                                          WINHTTP_ADDREQ_FLAG_ADD))
                headers_ok = false;
        }
        if (headers_ok && include_range && include_if_range && saved) {
            std::wstring line = L"If-Range: " + saved.value;
            if (!WinHttpAddRequestHeaders(http_request.h, line.c_str(), DWORD(-1),
                                          WINHTTP_ADDREQ_FLAG_ADD))
                headers_ok = false;
        }
        if (!headers_ok ||
            !WinHttpSendRequest(http_request.h, WINHTTP_NO_ADDITIONAL_HEADERS, 0,
                                WINHTTP_NO_REQUEST_DATA, 0, 0, 0) ||
            !WinHttpReceiveResponse(http_request.h, nullptr)) {
            result.win32_error = GetLastError();
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "transport_error");
        }
        DWORD status_value = 0, status_bytes = sizeof(status_value);
        if (!WinHttpQueryHeaders(http_request.h,
                                 WINHTTP_QUERY_STATUS_CODE |
                                     WINHTTP_QUERY_FLAG_NUMBER,
                                 WINHTTP_HEADER_NAME_BY_INDEX, &status_value,
                                 &status_bytes, WINHTTP_NO_HEADER_INDEX)) {
            result.win32_error = GetLastError();
            result.sink_offset = write_offset;
            return finish(FetchOutcome::transport_error, "transport_error");
        }
        status = int(status_value);
        } else
#endif
        {
            // The attested session above is a route gate ONLY; it never opens
            // a hostname connection. Direct hops resolve every answer afresh
            // for this iteration (including same-URL retries), validate the
            // full set, then dial exactly the validated literal. Named-proxy
            // hops use the separate proxied transport and never resolve the
            // origin in this client.
            if (request.access_type != WINHTTP_ACCESS_TYPE_DEFAULT_PROXY) {
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected, "unsupported_proxy_route");
            }
            capture_parity::Url target;
            std::string url_text = detail::narrow(current_url);
            if (!capture_parity::parse_url(url_text, target)) {
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected, "invalid_url");
            }
            if (capture_parity::is_alternate_numeric_host(target.host)) {
                result.network_reject = capture_parity::NetworkReject::alternate_numeric_host;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected,
                              capture_parity::network_reject_name(result.network_reject));
            }
            std::vector<std::string> addresses;
            if (route.kind == download_proxy_policy::RoutePlan::Kind::direct) {
                addresses = resolve_addresses(target.host, target.port);
                auto verdict = request.allow_private_manual
                    ? detail::validate_manual_target(url_text, addresses)
                    : capture_parity::validate_public_target(url_text, addresses);
                if (verdict != capture_parity::NetworkReject::none &&
                    !request.allow_private_validation_skip) {
                    result.network_reject = verdict;
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::rejected,
                                  capture_parity::network_reject_name(verdict));
                }
                if (addresses.empty() || !pinned_probe::is_ip_literal(addresses.front())) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::rejected, "invalid_dns_address");
                }
            }
            std::size_t scheme_end = url_text.find("://") + 3;
            std::size_t authority_end = url_text.find_first_of("/?#", scheme_end);
            std::string authority = url_text.substr(scheme_end,
                authority_end == std::string::npos ? std::string::npos
                                                   : authority_end - scheme_end);
            std::string target_path = authority_end == std::string::npos ? "/"
                : url_text[authority_end] == '/' ? url_text.substr(authority_end)
                                                  : "/" + url_text.substr(authority_end);
            if (auto fragment = target_path.find('#'); fragment != std::string::npos)
                target_path.erase(fragment);
            if (target_path.empty()) target_path = "/";
            std::map<std::string, std::string> outgoing;
            // D5: the pinned raw-request writer emits Host first and then
            // these headers in std::map (case-sensitive) order, so a captured
            // name keeps its case but relative order is alphabetical. On the
            // WinHTTP branch the app does not control wire order/case at all.
            for (const auto& [name, value] : headers) {
                std::wstring key = detail::ascii_lower(name);
                if (key == L"accept-encoding") continue; // always identity
                std::string n = detail::narrow(name), v = detail::narrow(value);
                if (!pinned_probe::valid_header_name(n) ||
                    (value.size() && v.empty())) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::bad_request, "invalid_headers");
                }
                outgoing[n] = v;
            }
            if (include_range) {
                outgoing["Range"] = "bytes=" + std::to_string(effective.start) +
                    "-" + (effective.end ? std::to_string(*effective.end)
                                         : std::string{});
                if (include_if_range && saved)
                    outgoing["If-Range"] = detail::narrow(saved.value);
            }
            bool have_agent = false;
            for (const auto& [name, value] : outgoing) {
                (void)value;
                if (pinned_probe::lower_ascii(name) == "user-agent")
                    have_agent = true;
            }
            if (!have_agent) outgoing["User-Agent"] = detail::narrow(
                request.user_agent.empty() ? L"MyDM Native/0.1" : request.user_agent);
            pinned_probe::Options options;
            options.max_body_bytes = std::numeric_limits<std::size_t>::max();
            options.timeouts = {request.timeout_connect_ms, request.timeout_send_ms,
                                request.timeout_receive_ms};
            options.stop_flag = request.stop;
            options.on_headers = [&](unsigned code,
                                     const std::map<std::string, std::string>& fields) {
                pinned_headers = fields;
                if (code != 200 && code != 206) return false;
                auto encoding = fields.find("content-encoding");
                if (encoding != fields.end() &&
                    pinned_probe::lower_ascii(pinned_probe::trim_ascii(
                        encoding->second)) != "identity")
                    return false;
                auto field = [&](const char* name) -> std::wstring {
                    auto it = fields.find(name);
                    return it == fields.end() ? L"" : detail::wide(it->second);
                };
                auto live_head = http_parity::select_validator(
                    std::wstring_view(field("etag")),
                    std::wstring_view(field("last-modified")));
                http_parity::RangeRequest assessed = effective;
                assessed.ranged = include_range;
                assessed.sent_if_range = include_if_range;
                auto decision = http_parity::assess_response(
                    int(code), assessed, std::wstring_view(field("content-range")),
                    std::wstring_view(field("content-length")), saved, live_head);
                bool fresh_full = decision == http_parity::RangeDecision::restart_zero &&
                    code == 200 && !effective.end && write_offset == 0 &&
                    !effective.has_saved_bytes && !reset_used;
                if (decision != http_parity::RangeDecision::accept && !fresh_full)
                    return false;
                if (code == 206) {
                    auto range = http_parity::parse_content_range(
                        std::wstring_view(field("content-range")));
                    if (!range || range->last == UINT64_MAX) return false;
                    pinned_expected_end = range->last + 1;
                    pinned_has_end = true;
                } else if (auto length = http_parity::parse_content_length(
                               std::wstring_view(field("content-length")))) {
                    if (*length > UINT64_MAX - write_offset) return false;
                    pinned_expected_end = write_offset + *length;
                    pinned_has_end = true;
                }
                if (include_range && effective.end) {
                    if (*effective.end == UINT64_MAX) return false;
                    pinned_expected_end = *effective.end + 1;
                    pinned_has_end = true;
                }
                if (code == 200 && request.begin_full &&
                    !request.begin_full(pinned_has_end ? pinned_expected_end : 0,
                                        live_head.value)) {
                    begin_full_failed = true;
                    return false;
                }
                pinned_body_accepted = true;
                return true;
            };
            options.on_body = [&](const char* data, std::size_t size) {
                pinned_body_started = true;
                if (!pinned_body_accepted || size > UINT64_MAX - write_offset ||
                    (pinned_has_end &&
                     (write_offset > pinned_expected_end ||
                      size > pinned_expected_end - write_offset))) {
                    pinned_callback_outcome = FetchOutcome::protocol_error;
                    pinned_callback_reason = "overlong_response";
                    return false;
                }
                if (request.stop && request.stop->load()) {
                    pinned_callback_outcome = FetchOutcome::stopped;
                    pinned_callback_reason = "stopped";
                    return false;
                }
                if (request.generation_check && !request.generation_check()) {
                    pinned_callback_outcome = FetchOutcome::reset_aborted;
                    pinned_callback_reason = "reset_aborted";
                    return false;
                }
                if (request.acquire && !request.acquire(size)) {
                    pinned_callback_outcome = FetchOutcome::stopped;
                    pinned_callback_reason = "stopped";
                    return false;
                }
                if (request.generation_check && !request.generation_check()) {
                    pinned_callback_outcome = FetchOutcome::reset_aborted;
                    pinned_callback_reason = "reset_aborted";
                    return false;
                }
                bool sunk = request.sink
                    ? request.sink(data, size, write_offset)
                    : file_sink_write(request.file_sink, data, size, write_offset);
                if (!sunk) {
                    pinned_callback_outcome = FetchOutcome::callback_failed;
                    pinned_callback_reason = "sink_failed";
                    return false;
                }
                write_offset += size;
                pinned_written += size;
                return true;
            };
            if (route.kind == download_proxy_policy::RoutePlan::Kind::named_proxy) {
                // Separate proxied transport: CONNECT for https with origin
                // SNI/certificate verification, absolute-form for http. The
                // proxy resolves the origin, so no target pinning is claimed.
                result.proxied_transport = true;
                proxied_probe::Proxy proxy;
                proxy.host = route.proxy.host;
                proxy.port = route.proxy.port;
                pinned_result = proxied_probe::proxy_get(
                    target.https, proxy, target.host, authority, target.port,
                    target_path, outgoing, options);
            } else {
                options.direct_only_attested = true;
                pinned_result = pinned_probe::pinned_get(
                    target.https, addresses.front(), target.host, authority,
                    target.port, target_path, outgoing, options);
            }
            status = int(pinned_result.http_status);
            if (begin_full_failed) {
                result.sink_offset = write_offset;
                return finish(FetchOutcome::callback_failed, "begin_full_failed");
            }
            if (pinned_result.outcome == pinned_probe::Outcome::proxy_refused) {
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected, "proxy_refused");
            }
            if (pinned_result.outcome == pinned_probe::Outcome::proxy_connect_failed ||
                pinned_result.outcome == pinned_probe::Outcome::proxy_tunnel_failed) {
                result.win32_error = pinned_result.win32_error;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::transport_error,
                              pinned_probe::outcome_name(pinned_result.outcome));
            }
            if (!status) {
                result.win32_error = pinned_result.win32_error;
                result.sink_offset = write_offset;
                if (pinned_result.outcome == pinned_probe::Outcome::cancelled)
                    return finish(FetchOutcome::stopped, "stopped");
                if (pinned_result.outcome == pinned_probe::Outcome::cert_expired ||
                    pinned_result.outcome == pinned_probe::Outcome::cert_wrong_name ||
                    pinned_result.outcome == pinned_probe::Outcome::cert_untrusted ||
                    pinned_result.outcome == pinned_probe::Outcome::cert_revoked ||
                    pinned_result.outcome == pinned_probe::Outcome::cert_invalid)
                    return finish(FetchOutcome::rejected,
                                  pinned_probe::outcome_name(pinned_result.outcome));
                return finish(FetchOutcome::transport_error,
                              pinned_probe::outcome_name(pinned_result.outcome));
            }
        }
        auto header = [&](DWORD kind) -> std::wstring {
            if (!request.pinned_transport)
                return detail::query_header_code(http_request.h, kind);
            const char* name = nullptr;
            switch (kind) {
            case WINHTTP_QUERY_ETAG: name = "etag"; break;
            case WINHTTP_QUERY_LAST_MODIFIED: name = "last-modified"; break;
            case WINHTTP_QUERY_CONTENT_RANGE: name = "content-range"; break;
            case WINHTTP_QUERY_CONTENT_LENGTH: name = "content-length"; break;
            case WINHTTP_QUERY_RETRY_AFTER: name = "retry-after"; break;
            default: return L"";
            }
            auto it = pinned_headers.find(name);
            return it == pinned_headers.end() ? L"" : detail::wide(it->second);
        };
        auto named_header = [&](const char* name, const wchar_t* wide_name) {
            if (!request.pinned_transport)
                return detail::query_header_name(http_request.h, wide_name);
            auto it = pinned_headers.find(name);
            return it == pinned_headers.end() ? L"" : detail::wide(it->second);
        };
        result.http_status = status;
        result.final_url = current_url;
        result.auth_challenge =
            named_header("www-authenticate", L"WWW-Authenticate");
        const std::wstring etag =
            header(WINHTTP_QUERY_ETAG);
        const std::wstring last_modified = header(WINHTTP_QUERY_LAST_MODIFIED);
        const http_parity::Validator<wchar_t> live =
            http_parity::select_validator(std::wstring_view(etag),
                                          std::wstring_view(last_modified));
        result.validator = live.value; // never inherit a redirect's ETag

        // --- Redirect hop -------------------------------------------------
        if (detail::is_redirect_status(status)) {
            const std::wstring location =
                named_header("location", L"Location");
            if (capture_parity::trim(detail::narrow(location)).empty()) {
                result.redirect_reason =
                    http_parity::DownloadRedirectReason::missing_location;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected, "missing_location");
            }
            if (request.checkpoint) {
                ++result.checkpoint_count;
                if (!request.checkpoint(write_offset)) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::callback_failed, "checkpoint_failed");
                }
            }
            const std::string current_narrow = detail::narrow(current_url);
            capture_parity::RedirectResolution resolved =
                capture_parity::resolve_redirect_target(
                    current_narrow, detail::narrow(location));
            if (!resolved.ok) {
                result.network_reject = resolved.reason;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected,
                              capture_parity::network_reject_name(resolved.reason));
            }
            const std::string target_narrow = resolved.url;
            const std::wstring target_wide = detail::wide(target_narrow);

            if (!request.allow_private_validation_skip) {
                if (route.kind ==
                    download_proxy_policy::RoutePlan::Kind::named_proxy) {
                    // The proxy resolves the target on this route, so there is
                    // no client-side address set to validate or pin. Keep the
                    // provider-independent checks: URL shape, hop budget and
                    // the https downgrade rule.
                    capture_parity::Url from, to;
                    capture_parity::NetworkReject reason =
                        capture_parity::NetworkReject::none;
                    if (result.redirect_count >= request.max_hops)
                        reason = capture_parity::NetworkReject::too_many_redirects;
                    else if (!capture_parity::parse_url(current_narrow, from) ||
                             !capture_parity::parse_url(target_narrow, to))
                        reason = capture_parity::NetworkReject::invalid_url;
                    else if (from.https && !to.https)
                        reason = capture_parity::NetworkReject::https_downgrade;
                    else if (capture_parity::is_alternate_numeric_host(to.host))
                        reason = capture_parity::NetworkReject::alternate_numeric_host;
                    if (reason != capture_parity::NetworkReject::none) {
                        result.network_reject = reason;
                        result.sink_offset = write_offset;
                        return finish(
                            FetchOutcome::rejected,
                            capture_parity::network_reject_name(reason));
                    }
                } else {
                std::vector<std::string> addresses = resolve_addresses(
                    resolved.parsed.host, resolved.parsed.port);
                capture_parity::NetworkReject reason =
                    capture_parity::NetworkReject::none;
                if (request.allow_private_manual) {
                    if (result.redirect_count >= request.max_hops)
                        reason = capture_parity::NetworkReject::too_many_redirects;
                    else if (capture_parity::lower(current_narrow).rfind(
                                 "https://", 0) == 0 &&
                             capture_parity::lower(target_narrow).rfind(
                                 "http://", 0) == 0)
                        reason = capture_parity::NetworkReject::https_downgrade;
                    else
                        reason = detail::validate_manual_target(
                            target_narrow, addresses);
                } else {
                    capture_parity::RedirectDecision verdict =
                        capture_parity::validate_redirect_target(
                            current_narrow, target_narrow, addresses,
                            result.redirect_count, request.max_hops);
                    reason = verdict.reason;
                }
                if (reason != capture_parity::NetworkReject::none) {
                    result.network_reject = reason;
                    result.sink_offset = write_offset;
                    return finish(
                        FetchOutcome::rejected,
                        capture_parity::network_reject_name(reason));
                }
                }
            }

            if (!effective.ranged) {
                // Fresh non-ranged GET: nothing is saved, so nothing can be
                // mixed. assess_download_redirect intentionally rejects
                // non-ranged input, so this branch follows the capture
                // policy validation above only, without Range/If-Range and
                // without a reprobe.
                if (result.redirect_count >= request.max_hops) {
                    result.redirect_reason =
                        http_parity::DownloadRedirectReason::too_many_redirects;
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::rejected, "too_many_redirects");
                }
                if (!capture_parity::same_origin(current_narrow, target_narrow))
                    headers = capture_parity::filter_headers_for_cross_origin_hop(
                        headers, original_page_referer);
                current_url = target_wide;
                ++result.redirect_count;
                continue;
            }

            http_parity::DownloadRedirectInput<wchar_t> input;
            input.range = effective;
            input.range.sent_if_range = include_if_range;
            input.status = status;
            input.current_url = std::wstring_view(current_url);
            input.target_url = std::wstring_view(target_wide);
            input.method = L"GET";
            input.hops_followed = result.redirect_count;
            input.max_hops = request.max_hops;
            input.saved_validator = saved;
    input.ignore_last_modified = request.ignore_last_modified;
            http_parity::DownloadRedirectDecision phase1 =
                http_parity::assess_download_redirect(input);
            if (phase1.action == http_parity::DownloadRedirectAction::reject) {
                result.redirect_reason = phase1.reason;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected,
                              std::string(http_parity::download_redirect_reason_name(
                                  phase1.reason)));
            }
            if (!phase1.keep_captured_headers)
                headers = capture_parity::filter_headers_for_cross_origin_hop(
                    headers, original_page_referer);

            const bool any_saved = effective.has_saved_bytes || effective.start > 0;
            ReprobeResult reprobed;
            bool have_reprobe = false;
            if (request.reprobe) {
                // Reprobe is itself a network request outside this helper.
                // Refuse unsupported proxy routes before invoking it; the
                // next transfer hop also checks again on its own session.
                if (request.proxy_route || request.proxy_route_direct) {
                    detail::InternetHandle probe_session;
                    probe_session.h = WinHttpOpen(
                        request.user_agent.empty() ? L"MyDM Native/0.1"
                                                   : request.user_agent.c_str(),
                        request.access_type, WINHTTP_NO_PROXY_NAME,
                        WINHTTP_NO_PROXY_BYPASS, 0);
                    if (!probe_session.h) {
                        result.win32_error = GetLastError();
                        result.sink_offset = write_offset;
                        return finish(FetchOutcome::transport_error, "transport_error");
                    }
                    if (request.configure_session &&
                        !request.configure_session(probe_session.h)) {
                        result.sink_offset = write_offset;
                        return finish(FetchOutcome::transport_error,
                                      "configure_session_failed");
                    }
                    if (route_for(probe_session.h, target_wide).kind ==
                        download_proxy_policy::RoutePlan::Kind::unsupported) {
                        result.sink_offset = write_offset;
                        return finish(FetchOutcome::rejected,
                                      "unsupported_proxy_route");
                    }
                }
                ++result.reprobe_count;
                reprobed = request.reprobe(target_wide);
                have_reprobe = reprobed.ok;
                if (!reprobed.ok) {
                    result.sink_offset = write_offset;
                    result.http_status = reprobed.http_status;
                    // A rate-limited or temporarily unavailable target is not
                    // a permanent address failure: let the caller back off
                    // (honouring Retry-After) instead of surfacing a fatal
                    // "reprobe_failed".
                    if (reprobed.http_status == 429 ||
                        reprobed.http_status == 503) {
                        result.retry_after = reprobed.retry_after;
                        return finish(FetchOutcome::retryable,
                                      "reprobe_retryable");
                    }
                    return finish(FetchOutcome::rejected, "reprobe_failed");
                }
            } else if (any_saved) {
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected, "reprobe_failed");
            }

            input.has_reprobe = have_reprobe;
            input.reprobed_total = reprobed.total;
            input.reprobed_validator = http_parity::saved_validator(
                std::wstring_view(reprobed.validator));
            http_parity::DownloadRedirectDecision phase2 =
                http_parity::assess_download_redirect(input);
            if (phase2.action == http_parity::DownloadRedirectAction::reject) {
                result.redirect_reason = phase2.reason;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::rejected,
                              std::string(http_parity::download_redirect_reason_name(
                                  phase2.reason)));
            }
            if (!phase2.keep_captured_headers)
                headers = capture_parity::filter_headers_for_cross_origin_hop(
                    headers, original_page_referer);

            if (phase2.restart_from_zero) {
                result.redirect_reason = phase2.reason;
                std::uint64_t new_start = 0;
                int reset_status = perform_reset(new_start, have_reprobe ? &reprobed : nullptr);
                if (reset_status == 0) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::callback_failed, "reset_failed");
                }
                if (reset_status < 0) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::restart_required,
                                  std::string(http_parity::download_redirect_reason_name(
                                      phase2.reason)));
                }
                saved = input.reprobed_validator;
                if (reprobed.total) effective.known_total = reprobed.total;
                effective.has_saved_bytes = false;
                effective.start = new_start;
                write_offset = new_start;
                result.bytes_written = 0;
                if (new_start == 0 && !request.preserve_segment_bounds) {
                    effective.ranged = false;
                    effective.end.reset();
                    include_range = false;
                    include_if_range = false;
                } else {
                    effective.ranged = true;
                    include_range = true;
                    include_if_range = request.preserve_segment_bounds &&
        !request.suppress_if_range &&
        http_parity::send_if_range(saved, request.ignore_last_modified);
                }
                current_url = target_wide;
                ++result.redirect_count;
                continue;
            }

            // follow_reprobe: preserve (Range+If-Range) or fresh bounds.
            if (have_reprobe && !phase2.preserve_partial) {
                // Nothing was saved anywhere: adopt the reprobed
                // representation and derive bounds from it, but do not
                // claim a checkpoint was preserved.
                saved = input.reprobed_validator;
                if (reprobed.total) effective.known_total = reprobed.total;
                effective.has_saved_bytes = false;
            }
            include_range = true;
            include_if_range = phase2.keep_range_if_range &&
        !request.suppress_if_range &&
        http_parity::send_if_range(saved, request.ignore_last_modified);
            current_url = target_wide;
            ++result.redirect_count;
            continue;
        }

        // --- Retryable / other non-success statuses -----------------------
        const http_parity::HttpDisposition disposition =
            http_parity::classify_http(status);
        result.disposition = disposition;
        // Retry-After is meaningful for every non-success answer, including
        // a 403/410 refusal (the refusal policy treats it as busy).
        if (status != 200 && status != 206) {
            result.retry_after = named_header("retry-after", L"Retry-After");
            if (result.retry_after.empty())
                result.retry_after = header(WINHTTP_QUERY_RETRY_AFTER);
            auto now = std::chrono::time_point_cast<std::chrono::seconds>(
                std::chrono::system_clock::now());
            result.retry_after_seconds = http_parity::retry_delay(
                0, 0.0, std::wstring_view(result.retry_after), now);
        }
        if (disposition == http_parity::HttpDisposition::retryable ||
            disposition == http_parity::HttpDisposition::server_busy) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::retryable, "retryable");
        }
        if (status != 200 && status != 206) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::protocol_error,
                          status == 416 ? "range_416" : "http_status");
        }

        // --- 200 / 206: validate BEFORE writing any byte ------------------
        const std::wstring content_range = header(WINHTTP_QUERY_CONTENT_RANGE);
        const std::wstring content_length = header(WINHTTP_QUERY_CONTENT_LENGTH);
        http_parity::RangeRequest assessed = effective;
        assessed.ranged = include_range;
        assessed.sent_if_range = include_if_range;
        http_parity::RangeDecision decision = http_parity::assess_response(
            status, assessed, std::wstring_view(content_range),
            std::wstring_view(content_length), saved, live);
        result.range_decision = decision;

        if (decision ==
            http_parity::RangeDecision::retry_without_if_range) {
            if (!retry_without_used) {
                retry_without_used = true;
                include_if_range = false;
                continue; // same URL, plain Range, no sleeping here
            }
            decision = http_parity::RangeDecision::restart_confirm;
        }

        if (decision == http_parity::RangeDecision::restart_confirm) {
            result.range_decision = decision;
            // A 200 answer to Range is retried twice (without If-Range) before
            // asking the user; never truncate or restart automatically here.
            if (status == 200 && include_range && range_200_retries < 2) {
                ++range_200_retries;
                include_if_range = false;
                continue;
            }
            result.sink_offset = write_offset;
            return finish(FetchOutcome::restart_required,
                          status == 200 ? "resume_unsupported"
                                        : "resume_changed");
        }

        if (decision == http_parity::RangeDecision::restart_zero) {
            // Nothing committed + open-ended + offset 0: this very 200 IS
            // the fresh full representation; accept it in place below.
            const bool accept_full_in_place =
                status == 200 && !effective.end && write_offset == 0 &&
                !effective.has_saved_bytes && !reset_used;
            if (!accept_full_in_place) {
                std::uint64_t new_start = 0;
                int reset_status = perform_reset(new_start);
                if (reset_status == 0) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::callback_failed, "reset_failed");
                }
                if (reset_status < 0) {
                    result.sink_offset = write_offset;
                    return finish(FetchOutcome::restart_required, "restart_zero");
                }
                saved = live;
                effective.has_saved_bytes = false;
                effective.start = new_start;
                write_offset = new_start;
                result.bytes_written = 0;
                if (auto length =
                        http_parity::parse_content_length(std::wstring_view(content_length)))
                    effective.known_total = *length;
                if (status == 206) {
                    if (auto range = http_parity::parse_content_range(
                            std::wstring_view(content_range)))
                        effective.known_total = range->total;
                }
                if (new_start == 0 && !request.preserve_segment_bounds) {
                    effective.ranged = false;
                    effective.end.reset();
                    include_range = false;
                    include_if_range = false;
                } else {
                    effective.ranged = true;
                    include_range = true;
                    include_if_range = false;
                }
                continue; // same URL, fresh request after the reset
            }
            decision = http_parity::RangeDecision::accept;
            result.range_decision = decision;
        }

        if (decision != http_parity::RangeDecision::accept) {
            result.sink_offset = write_offset;
            return finish(FetchOutcome::protocol_error,
                          decision == http_parity::RangeDecision::range_416
                              ? "range_416"
                              : std::string("range_decision:") +
                                    range_decision_name(decision));
        }

        // Accepted: establish the known total, then stream to the sink.
        std::uint64_t expected_end_plus_one = 0;
        bool has_expected_end = false;
        if (status == 206) {
            if (auto range = http_parity::parse_content_range(
                    std::wstring_view(content_range))) {
                result.total = range->total;
                expected_end_plus_one = range->last + 1;
                has_expected_end = true;
            }
        }
        if (auto length =
                http_parity::parse_content_length(std::wstring_view(content_length))) {
            if (status == 200)
                result.total = include_range ? *length : response_start_offset + *length;
            if (effective.known_total && !result.total)
                result.total = effective.known_total;
        }
        if (!result.total && effective.known_total)
            result.total = effective.known_total;
        if (include_range && effective.end) {
            expected_end_plus_one = *effective.end + 1;
            has_expected_end = true;
        }

        std::uint64_t written_this_response = pinned_written;
        char buffer[65536];
#ifdef MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY
        while (!request.pinned_transport) {
            if (request.stop && request.stop->load()) {
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::stopped, "stopped");
            }
            if (request.generation_check && !request.generation_check()) {
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::reset_aborted, "reset_aborted");
            }
            DWORD available = 0;
            if (!WinHttpQueryDataAvailable(http_request.h, &available)) {
                result.win32_error = GetLastError();
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::transport_error, "transport_error");
            }
            if (!available) break; // WinHTTP end of this response body
            DWORD wanted = DWORD(std::min<std::size_t>(available, sizeof(buffer)));
            if (has_expected_end && write_offset + wanted > expected_end_plus_one)
                wanted = DWORD(expected_end_plus_one - write_offset);
            if (!wanted) {
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::protocol_error, "overlong_response");
            }
            if (request.acquire && !request.acquire(wanted)) {
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::stopped, "stopped");
            }
            DWORD count = 0;
            if (!WinHttpReadData(http_request.h, buffer, wanted, &count) ||
                !count) {
                result.win32_error = GetLastError();
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::transport_error, "transport_error");
            }
            // A peer may have claimed a reset while WinHttpReadData blocked:
            // re-check before the sink so no old-representation byte lands
            // after the generation bump (the resetter truncates only once
            // this worker has left, and this buffer is dropped unwritten).
            if (request.generation_check && !request.generation_check()) {
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::reset_aborted, "reset_aborted");
            }
            bool sunk = request.sink
                ? request.sink(buffer, count, write_offset)
                : file_sink_write(request.file_sink, buffer, count, write_offset);
            if (!sunk) {
                result.bytes_written = written_this_response;
                result.sink_offset = write_offset;
                return finish(FetchOutcome::callback_failed, "sink_failed");
            }
            write_offset += count;
            written_this_response += count;
        }
#endif

        result.bytes_written = written_this_response;
        result.sink_offset = write_offset;
        if (request.pinned_transport && !pinned_result.ok()) {
            result.win32_error = pinned_result.win32_error;
            if (pinned_body_started &&
                pinned_result.outcome == pinned_probe::Outcome::callback_failed)
                return finish(pinned_callback_outcome, pinned_callback_reason);
            if (pinned_result.outcome == pinned_probe::Outcome::cancelled)
                return finish(FetchOutcome::stopped, "stopped");
            return finish(FetchOutcome::transport_error,
                          pinned_probe::outcome_name(pinned_result.outcome));
        }
        if (has_expected_end && write_offset != expected_end_plus_one) {
            return finish(FetchOutcome::protocol_error, "short_read");
        }
        if (!include_range && result.total && write_offset != result.total &&
            status == 200 && write_offset < result.total) {
            return finish(FetchOutcome::protocol_error, "short_read");
        }
        if (!result.total) result.total = write_offset;
        return finish(FetchOutcome::complete, "");
    }

    result.sink_offset = write_offset;
    result.redirect_reason = http_parity::DownloadRedirectReason::too_many_redirects;
    return finish(FetchOutcome::rejected, "too_many_redirects");
}

// ---- Transfer adapter implementations -------------------------------------
namespace detail {

struct AdapterCore {
    std::wstring url;
    http_parity::RangeRequest range{};
    std::wstring saved_validator;
    bool suppress_if_range = false;
    std::vector<std::pair<std::wstring, std::wstring>> headers;
    std::wstring user_agent = L"MyDM Native/0.1";
    DWORD access_type = WINHTTP_ACCESS_TYPE_DEFAULT_PROXY;
    bool pinned_transport = false;
    ResetBarrier* barrier = nullptr;
    std::uint64_t expected_barrier_generation = ResetBarrier::kInvalidGeneration;
    int barrier_timeout_ms = 60000;
    bool allow_private_validation_skip = false;
    bool allow_private_manual = false;
    std::size_t max_hops = http_parity::kMaxDownloadRedirectHops;
    int timeout_resolve_ms = 5000;
    int timeout_connect_ms = 5000;
    int timeout_send_ms = 5000;
    int timeout_receive_ms = 15000;
    TransferCallbacks callbacks;
};

struct AdapterState {
    bool reset_claim_lost = false;
    bool reset_wait_failed = false;
    bool reset_action_failed = false;
    bool reset_executed = false;
    bool stale_generation_refused = false; // sink/checkpoint gate fired
};

inline TransferOutcome run_transfer_adapter(const AdapterCore& core) {
    TransferCallbacks& cb = const_cast<TransferCallbacks&>(core.callbacks);
    const std::function<bool()> stop_pred = [&cb] {
        return cb.stop && cb.stop->load(std::memory_order_acquire);
    };

    auto bad_request_outcome = [&] {
        FetchResult fetch;
        fetch.outcome = FetchOutcome::bad_request;
        fetch.reject_reason = "bad_request";
        fetch.sink_offset = core.range.start;
        return map_fetch_result(fetch);
    };
    if (!cb.sink || core.url.empty()) return bad_request_outcome();

    ResetBarrier* barrier = core.barrier;
    const std::uint64_t generation_at_entry =
        barrier ? barrier->generation() : 0;
    auto stale_snapshot_outcome = [&] {
        FetchResult fetch;
        fetch.outcome = FetchOutcome::reset_aborted;
        fetch.reject_reason = "reset_aborted";
        fetch.sink_offset = core.range.start;
        TransferOutcome out = map_fetch_result(fetch);
        out.barrier_generation = barrier ? barrier->generation() : 0;
        return out;
    };
    if (barrier &&
        core.expected_barrier_generation != ResetBarrier::kInvalidGeneration &&
        core.expected_barrier_generation != generation_at_entry)
        return stale_snapshot_outcome(); // snapshot predates a peer reset
    const bool accepting_at_entry = !barrier || barrier->accepting_workers();
    if (barrier && !barrier->wait_until_accepting(stop_pred,
                                                  core.barrier_timeout_ms)) {
        // Another worker's reset window is still open (or stop/timeout):
        // do not enter fetch_download at all. Peers in this state simply
        // retry after their (short) backoff once the gate reopens.
        FetchResult fetch;
        fetch.sink_offset = core.range.start;
        if (stop_pred()) {
            fetch.outcome = FetchOutcome::stopped;
            fetch.reject_reason = "stopped";
        } else {
            fetch.outcome = FetchOutcome::reset_aborted;
            fetch.reject_reason = "reset_aborted";
        }
        TransferOutcome out = map_fetch_result(fetch);
        out.barrier_generation = barrier->generation();
        return out;
    }
    if (barrier && (!accepting_at_entry ||
                    barrier->generation() != generation_at_entry)) {
        // The caller snapshot was taken while a peer reset was pending
        // (possibly mid-reset, before the store update landed) or a reset
        // ran while this worker waited at the gate. Fetching with that
        // snapshot would, at best, trigger a redundant second reset.
        // Report reload/retry; the caller rebuilds its request from the
        // post-reset store state (capturing the generation first) and
        // calls again.
        return stale_snapshot_outcome();
    }

    ResetBarrier::WorkerGuard guard;
    if (barrier) guard = barrier->enter_worker();
    ResetBarrier::WorkerToken& token = guard.token;
    if (barrier && (token.generation != generation_at_entry ||
                    !barrier->is_current(token)))
        return stale_snapshot_outcome();

    AdapterState state;
    DownloadFetchRequest request;
    request.url = core.url;
    request.range = core.range;
    request.preserve_segment_bounds = core.range.end.has_value();
    request.saved_validator = core.saved_validator;
    request.suppress_if_range = core.suppress_if_range;
    request.headers = core.headers;
    request.user_agent = core.user_agent;
    request.access_type = core.access_type;
    request.pinned_transport = core.pinned_transport;
    request.configure_session = cb.configure_session;
    request.proxy_route_direct = cb.proxy_route_direct;
    request.proxy_route = cb.proxy_route;
    request.stop = cb.stop;
    request.acquire = cb.acquire;
    request.begin_full = cb.begin_full;
    request.max_hops = core.max_hops;
    request.allow_private_validation_skip = core.allow_private_validation_skip;
    request.allow_private_manual = core.allow_private_manual;
    request.timeout_resolve_ms = core.timeout_resolve_ms;
    request.timeout_connect_ms = core.timeout_connect_ms;
    request.timeout_send_ms = core.timeout_send_ms;
    request.timeout_receive_ms = core.timeout_receive_ms;
    if (barrier) {
        request.generation_check = [&barrier, &token] {
            return barrier->is_current(token);
        };
    }
    request.sink = [&cb, barrier, &token, &state](const void* data,
                                                  std::size_t size,
                                                  std::uint64_t offset) {
        if (barrier && !barrier->is_current(token)) {
            state.stale_generation_refused = true;
            return false;
        }
        return cb.sink(data, size, offset);
    };
    request.checkpoint = [&cb, barrier, &token, &state](std::uint64_t offset) {
        if (barrier && !barrier->is_current(token)) {
            state.stale_generation_refused = true;
            return false;
        }
        return !cb.checkpoint || cb.checkpoint(offset);
    };
    request.reprobe = cb.reprobe;
    auto run_caller_reset = [&cb](std::uint64_t& new_start, const ReprobeResult* probe) {
        if (cb.reset_ex)
            return cb.reset_ex(new_start, probe ? *probe : ReprobeResult{}, probe && probe->ok);
        if (cb.reset) return cb.reset(new_start);
        return false;
    };

    const bool caller_has_reset = bool(cb.reset_ex) || bool(cb.reset);
    if (barrier) {
        // Gated reset: claim the barrier, wait for peers to leave their
        // read loops, and only then run the caller's truncate/reset.
        request.reset_with_probe = [&](std::uint64_t& new_start, const ReprobeResult* probe) {
            if (barrier->begin_reset(token) ==
                ResetBarrier::kInvalidGeneration) {
                state.reset_claim_lost = true; // peer owns the reset window
                return false;
            }
            if (!barrier->wait_until_quiesced(token, stop_pred,
                                              core.barrier_timeout_ms)) {
                barrier->abort_reset(token);
                state.reset_wait_failed = true;
                return false;
            }
            const bool ok = run_caller_reset(new_start, probe);
            if (ok) {
                barrier->finish_reset(token);
                state.reset_executed = true;
            } else {
                barrier->abort_reset(token);
                state.reset_action_failed = true;
            }
            return ok;
        };
    } else if (caller_has_reset) {
        request.reset_with_probe = run_caller_reset;
    }
    // No barrier and no caller reset: leave request.reset empty so
    // fetch_download keeps its legacy no-saved-bytes fast path.

    FetchResult result = fetch_download(request);
    TransferOutcome out = map_fetch_result(result);
    out.barrier_generation = barrier ? barrier->generation() : 0;
    out.reset_executed = state.reset_executed;

    // fetch_download can only report callback_failed for a lost/stale
    // reset; the adapter knows better and remaps it to the retry state.
    if (state.reset_claim_lost) {
        out.outcome = CallerOutcome::retryable;
        out.was_reset_aborted = true;
        out.reload_segment = true;
        out.reload_row_state = true;
        out.checkpoint_before_retry = false;
        out.reset_claim_lost = true;
        out.reason = "reset_claim_lost";
    } else if (state.reset_wait_failed &&
               result.outcome == FetchOutcome::callback_failed) {
        if (stop_pred()) {
            out.outcome = CallerOutcome::paused;
            out.checkpoint_before_retry = true;
            out.reason = "stopped";
        } else {
            out.outcome = CallerOutcome::retryable;
            out.was_reset_aborted = true;
            out.reload_segment = true;
            out.reload_row_state = true;
            out.checkpoint_before_retry = false;
            out.reason = "reset_barrier_wait_failed";
        }
    } else if (state.stale_generation_refused &&
               result.outcome == FetchOutcome::callback_failed &&
               !state.reset_action_failed) {
        out.outcome = CallerOutcome::retryable;
        out.was_reset_aborted = true;
        out.reload_segment = true;
        out.reload_row_state = true;
        out.checkpoint_before_retry = false;
        out.reason = "reset_aborted";
    }
    if (cb.finish_segment && !out.was_reset_aborted &&
        out.outcome != CallerOutcome::error) {
        if (barrier && !barrier->is_current(token)) return stale_snapshot_outcome();
        if (!cb.finish_segment()) {
            out.outcome = CallerOutcome::error;
            out.reason = "segment_checkpoint_failed";
        }
    }
    return out; // guard leaves here, releasing a waiting resetter peer
}

} // namespace detail

// Segmented transfer: one attempt of transfer_segment. The caller owns the
// outer loop (checkpoint cadence in the sink, backoff on retryable, reload
// on was_reset_aborted) exactly as today; this call owns one fetch attempt
// plus, on restart_zero, the barrier-gated reset window.
inline TransferOutcome fetch_for_segment(const SegmentTransferRequest& req) {
    detail::AdapterCore core;
    core.url = req.url;
    core.range.start = req.segment_current;
    core.range.end = req.segment_end;
    core.range.known_total = req.known_total;
    core.range.ranged = true;
    core.range.has_saved_bytes = req.has_saved_bytes;
    core.range.ignore_last_modified = req.ignore_last_modified;
    core.saved_validator = req.saved_validator;
    core.suppress_if_range = req.suppress_if_range;
    core.headers = req.headers;
    core.user_agent = req.user_agent;
    core.access_type = req.access_type;
    core.pinned_transport = req.pinned_transport;
    core.barrier = req.barrier;
    core.expected_barrier_generation = req.expected_barrier_generation;
    core.barrier_timeout_ms = req.barrier_timeout_ms;
    core.allow_private_validation_skip = req.allow_private_validation_skip;
    core.allow_private_manual = req.allow_private_manual;
    core.max_hops = req.max_hops;
    core.timeout_resolve_ms = req.timeout_resolve_ms;
    core.timeout_connect_ms = req.timeout_connect_ms;
    core.timeout_send_ms = req.timeout_send_ms;
    core.timeout_receive_ms = req.timeout_receive_ms;
    core.callbacks = req.callbacks;
    return detail::run_transfer_adapter(core);
}

// Single-stream resume: one attempt of run_download_once's ranged request.
// done/total/validator live in the caller's row state; on complete the
// caller persists out.fetch.sink_offset / .total / .validator (~3390 splice).
inline TransferOutcome fetch_for_single_stream(
    const SingleStreamTransferRequest& req) {
    detail::AdapterCore core;
    core.url = req.url;
    core.range.start = req.done_offset;
    core.range.end = std::nullopt;
    core.range.known_total = req.known_total;
    core.range.ranged = req.done_offset > 0;
    core.range.has_saved_bytes = req.has_saved_bytes || req.done_offset > 0;
    core.range.ignore_last_modified = req.ignore_last_modified;
    core.saved_validator = req.saved_validator;
    core.suppress_if_range = req.suppress_if_range;
    core.headers = req.headers;
    core.user_agent = req.user_agent;
    core.access_type = req.access_type;
    core.pinned_transport = req.pinned_transport;
    core.barrier = req.barrier;
    core.expected_barrier_generation = req.expected_barrier_generation;
    core.barrier_timeout_ms = req.barrier_timeout_ms;
    core.allow_private_validation_skip = req.allow_private_validation_skip;
    core.allow_private_manual = req.allow_private_manual;
    core.max_hops = req.max_hops;
    core.timeout_resolve_ms = req.timeout_resolve_ms;
    core.timeout_connect_ms = req.timeout_connect_ms;
    core.timeout_send_ms = req.timeout_send_ms;
    core.timeout_receive_ms = req.timeout_receive_ms;
    core.callbacks = req.callbacks;
    return detail::run_transfer_adapter(core);
}

// ---- Historical main.cpp splice notes (adapter layer now wired) -----------
// Shared prerequisites (once, at the top of main.cpp):
//   #include "download_redirect.h"
//   try_segmented: declare one ResetBarrier barrier; BEFORE spawning
//   workers, pass &barrier into transfer_segment (new parameter). Its
//   lifetime must span all worker joins. run_download_once: declare one
//   ResetBarrier barrier for the single-stream attempt (or pass nullptr
//   to keep legacy behaviour).
//
// transfer_segment splice (replace the body of the inner attempt lambda;
// keep the existing outer while/backoff skeleton and file open):
//   Per attempt: req.expected_barrier_generation = barrier.generation()
//   captured BEFORE reloading part/row state for the snapshot below.
//   Build SegmentTransferRequest req{url=row.url,
//     segment_start=part.start, segment_current=part.current,
//     segment_end=part.end, known_total=row.size, has_saved_bytes=true,
//     saved_validator=row.validator, headers=parsed row.headers,
//     user_agent=app->user_agent, access_type=DEFAULT_PROXY,
//     barrier=&barrier, callbacks{...}} with:
//     stop=&stop;
//     configure_session=[&](HINTERNET s){ return apply_proxy(s, app); };
//     acquire=[&](size_t w){ return app->limiter.acquire(row.id, w, &stop); };
//     sink=[&](data,size,offset){ SetFilePointerEx(file.h, offset) &&
//       WriteFile(...); part.current=offset+size; progress_counter+=size;
//       400ms cadence: existing checkpoint()+PostMessageW(WM_UPDATED) };
//     checkpoint=[&](offset){ return FlushFileBuffers(file.h) &&
//       db.checkpoint(row.id, part.index, (long long)offset); };
//     reset_ex=[&](uint64_t& new_start, const ReprobeResult& hint,
//                  bool have_hint) {
//        // Runs ONLY quiesced: peers have left their read loops.
//        // Require a validated, same-size hint. Atomically invalidate
//        // every cursor and replace the validator without truncating.
//        // Set part.current = part.start; new_start = part.start.
//        // Peers reload (validator+size+segment) before retrying, so
//        // their next redirect reprobes as preserve, not restart_zero. };
//     reprobe=[&](url){ row copy with url=target ->
//       probe_segment_source(copy,...) mapped to ReprobeResult };
//   TransferOutcome out = fetch_for_segment(req);
//   Map: done->AttemptOutcome::done; paused->paused (checkpoint first);
//   error->fatal; retryable->existing backoff with out.retry_after.
//   finish_segment runs before leaving the barrier. On was_reset_aborted,
//   retry from a fresh store snapshot without checkpointing the stale one.
// Single-stream: begin_full installs the actual response identity before
// any new bytes are written; a reprobe alone never authorizes truncation.

} // namespace download_redirect
