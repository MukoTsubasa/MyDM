// Download transfer tuning: named constants and the pure policy decisions
// shared by the worker pool, the UI update path, the connect loop and the
// session connection-pressure tracker. Keeping the decisions here lets the
// fixture tests exercise them without Windows.
#pragma once
#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <string_view>

namespace download_tuning {

// H1: one FlushFileBuffers per job per interval instead of one per worker per
// 400 ms checkpoint. Pause, handoff, finish and shutdown still force a flush.
inline constexpr unsigned long long kGroupFlushIntervalMs = 1000;
// H2/H3: coalesce network chunks into large sequential writes, but never hold
// a non-empty buffer longer than this when the sink is still being called.
inline constexpr std::size_t kWriteCoalesceBytes = 1u << 20;
inline constexpr unsigned long long kWriteDrainMs = 250;
// H4: never steal a tail smaller than this, and rate-limit splits per job.
inline constexpr long long kMinSplitBytes = 256 * 1024;
inline constexpr unsigned long long kSplitIntervalMs = 1000;
// A split costs a redirect hop plus a TLS handshake. When every worker is
// busy, only steal a tail worth this many seconds at the donor's rate; an
// idle worker may take any tail that clears kMinSplitBytes. Start from a
// measured-plan placeholder and tune from the trace.
inline constexpr double kSplitSetupSeconds = 1.5;
// H6: a failed connect that moved bytes reconnects immediately. Independent
// bound so progress cannot keep the loop alive forever.
inline constexpr int kProgressReconnects = 8;
// Resume verification: sample this many segments, reading at most this many
// committed bytes immediately before each segment's cursor.
inline constexpr int kResumeSampleSegments = 4;
inline constexpr long long kResumeSampleBytes = 64 * 1024;
// H7: at most one WM_UPDATED post per interval, app-wide.
inline constexpr unsigned long long kUiUpdateCoalesceMs = 500;
// H5 pressure policy. Only events seen with >= 2 active connections count;
// transport errors need a burst inside the window; step-down is rate limited
// and recovers after a quiet period.
inline constexpr int kPressureMinActiveConnections = 2;
inline constexpr unsigned long long kPressureWindowMs = 60000;
inline constexpr int kTransportPressureEvents = 3;
inline constexpr unsigned long long kPressureCooldownMs = 30000;
inline constexpr unsigned long long kRecoveryStableMs = 60000;
inline constexpr int kPressureFloor = 2;

// H4: is a donor tail worth stealing? An idle helper may take any tail above
// the floor; when all workers are busy, require seconds-of-work.
inline bool split_worthwhile(long long remaining, double per_worker_bytes_per_sec,
                             bool idle_worker = true) {
    if (remaining < kMinSplitBytes) return false;
    if (idle_worker) return true;
    if (per_worker_bytes_per_sec <= 0.0) return true;
    const double worth = per_worker_bytes_per_sec * kSplitSetupSeconds;
    return double(remaining) >= worth;
}

// H4: at most one split per interval. last_split_ms == 0 means none yet.
inline bool split_allowed_now(unsigned long long now_ms,
                              unsigned long long last_split_ms) {
    return last_split_ms == 0 || now_ms - last_split_ms >= kSplitIntervalMs;
}

// H5: the user's configured/host-rule count wins; only a session step-down
// may lower it. There is no fixed captured-jobs cap.
inline int connection_ceiling(int configured, int adaptive) {
    int limit = std::max(1, configured);
    if (adaptive > 0) limit = std::min(limit, adaptive);
    return std::max(1, limit);
}

// ---- A1: whole-download stall clock ---------------------------------------
// One clock per job run, shared by every worker of that job. The data path
// only performs a relaxed atomic store of a monotonic millisecond value
// (GetTickCount64 in the app, an injected value in tests). "Quiet" is measured
// from the later of the run start and the last received byte, so a resume does
// not inherit an old run's quiet time. Bytes RECEIVED (including buffered
// ones) count, not bytes committed to disk.
inline constexpr unsigned long long kStallMs = 15000;

struct DownloadClock {
    std::atomic<unsigned long long> run_start{0};
    std::atomic<unsigned long long> last_data{0};

    void start_run(unsigned long long now_ms) {
        run_start.store(now_ms, std::memory_order_relaxed);
        last_data.store(0, std::memory_order_relaxed);
    }
    void on_data(unsigned long long now_ms) {
        last_data.store(now_ms, std::memory_order_relaxed);
    }
    bool has_data() const {
        return last_data.load(std::memory_order_relaxed) != 0;
    }
    unsigned long long quiet_for_ms(unsigned long long now_ms) const {
        const unsigned long long start =
            run_start.load(std::memory_order_relaxed);
        if (start == 0) return 0;
        const unsigned long long data =
            last_data.load(std::memory_order_relaxed);
        const unsigned long long since = data > start ? data : start;
        return now_ms > since ? now_ms - since : 0;
    }
    bool stalled(unsigned long long now_ms) const {
        return quiet_for_ms(now_ms) >= kStallMs;
    }
};

// ---- A2/A3: refusal policy and per-part retry ------------------------------
// A refusal is a status that may mean "this signed link expired" OR "this
// origin is limiting connections". Status alone cannot tell them apart, so
// the decision uses the stall clock, whether another worker is reading, and
// whether this job ever had data (a browser-captured job counts as having
// had data: its link may expire while it waits in the queue).
enum class RefusalAction {
    none,             // not a refusal; keep the existing classification
    wait_busy,        // connection pressure or transient busy: retry
    expired,          // stalled refusal: hand to the NEEDS_REFRESH flow
    invalid_response, // never any data and not captured: do not "refresh"
};

// Total no-data budget for busy/retryable answers (5xx, 408, 413, 425, 429,
// and refusals that keep being classified busy). After it the job fails with
// the existing busy/retryable code instead of retrying forever.
inline constexpr unsigned long long kBusyNoDataBudgetMs = 5ull * 60ull * 1000ull;
inline bool busy_budget_exhausted(unsigned long long quiet_ms) {
    return quiet_ms >= kBusyNoDataBudgetMs;
}

// 401 is a refusal only when the challenge is not one a site login can
// answer. Basic/NTLM/Negotiate keep the existing AUTH_REQUIRED behaviour.
// The challenge is "scheme [parameters]"; only the scheme token decides.
inline bool login_challenge_scheme(std::wstring_view scheme) {
    while (!scheme.empty() && (scheme.front() == L' ' || scheme.front() == L'\t'))
        scheme.remove_prefix(1);
    const std::size_t end = scheme.find_first_of(L" \t");
    if (end != std::wstring_view::npos) scheme = scheme.substr(0, end);
    auto equals = [&](const wchar_t* want) {
        std::size_t i = 0;
        for (; want[i]; ++i) {
            if (i >= scheme.size()) return false;
            wchar_t c = scheme[i];
            if (c >= L'A' && c <= L'Z') c = wchar_t(c - L'A' + L'a');
            if (c != want[i]) return false;
        }
        return i == scheme.size();
    };
    return equals(L"basic") || equals(L"ntlm") || equals(L"negotiate");
}

inline bool retryable_status(int status) {
    return status == 408 || status == 413 || status == 425 || status == 429 ||
           (status >= 500 && status < 600);
}

// `media_segment` additionally treats 404 as a refusal: a vanished HLS/DASH
// segment usually means the signed segment URL expired, not that the file is
// gone. 5xx/408/413/425/429 are always wait_busy (the caller applies the
// no-data budget).
inline bool refusal_status(int status, bool login_challenge = true,
                           bool media_segment = false) {
    switch (status) {
    case 403: case 410: case 419: case 440: case 498: return true;
    case 401: return !login_challenge;
    case 404: return media_segment;
    default: return false;
    }
}

struct RefusalInput {
    int status = 0;
    bool has_retry_after = false;
    bool stalled = false;
    // Any OTHER worker of this job currently has a response being read.
    bool another_worker_reading = false;
    // Ever received a byte in this run, or a browser-captured job.
    bool ever_received_data_or_captured = false;
    bool login_challenge = true; // 401 challenge is Basic/NTLM/Negotiate
    bool media_segment = false;  // HLS/DASH segment request
};

inline RefusalAction classify_refusal(const RefusalInput& in) {
    if (retryable_status(in.status)) return RefusalAction::wait_busy;
    if (!refusal_status(in.status, in.login_challenge, in.media_segment))
        return RefusalAction::none;
    // An explicit Retry-After always means busy, never expiry.
    if (in.has_retry_after) return RefusalAction::wait_busy;
    // While the job is moving (or another worker is reading) this is a
    // per-connection limit answered with a refusal, not an expired link.
    if (!in.stalled || in.another_worker_reading)
        return RefusalAction::wait_busy;
    if (!in.ever_received_data_or_captured)
        return RefusalAction::invalid_response;
    return RefusalAction::expired;
}

// A3 per-part backoff: 1, 2, 4, 8 then 10 seconds, each plus up to 25%
// jitter so refused parts do not return together. Retry-After (already
// converted to seconds by the caller) is honoured, capped at five minutes.
inline constexpr int kRefusalBackoffStepsMs[] = {1000, 2000, 4000, 8000, 10000};
inline constexpr int kRefusalBackoffCount = 5;
inline constexpr int kRefusalJitterPercent = 25;
inline constexpr int kRefusalRetryAfterCapSeconds = 300;

inline int refusal_backoff_ms(int attempt, double unit_sample,
                              int retry_after_seconds = 0) {
    const int step = attempt < 0 ? 0
        : (attempt >= kRefusalBackoffCount ? kRefusalBackoffCount - 1 : attempt);
    const int base = kRefusalBackoffStepsMs[step];
    if (!(unit_sample >= 0.0)) unit_sample = 0.0; // also NaN
    if (unit_sample > 1.0) unit_sample = 1.0;
    const int jitter = int(double(base) *
        (double(kRefusalJitterPercent) / 100.0) * unit_sample);
    int delay = base + jitter;
    if (retry_after_seconds > 0) {
        const int capped = retry_after_seconds > kRefusalRetryAfterCapSeconds
            ? kRefusalRetryAfterCapSeconds : retry_after_seconds;
        delay = std::max(delay, capped * 1000);
    }
    return delay;
}

// Seconds still to wait, for the "retrying in N s" status overlay.
inline int wait_seconds_remaining(unsigned long long deadline_ms,
                                  unsigned long long now_ms) {
    if (deadline_ms <= now_ms) return 0;
    return int((deadline_ms - now_ms + 999ull) / 1000ull);
}

// ---- C1: bounded mid-download refresh gate --------------------------------
// A refresh is allowed when the job was never refreshed in this session, or
// when it has received MORE bytes than at the last refresh AND the minimum
// interval has passed. The entry is forgotten on completion/deletion; after
// an app restart the map is empty, so one refresh is allowed again.
inline constexpr unsigned long long kRefreshMinIntervalMs = 30000;

struct RefreshGate {
    bool used = false;
    long long bytes = 0;
    unsigned long long when_ms = 0;
};

inline bool refresh_allowed(const RefreshGate& gate, long long done,
                            unsigned long long now_ms,
                            unsigned long long min_interval_ms =
                                kRefreshMinIntervalMs) {
    if (!gate.used) return true;
    if (done <= gate.bytes) return false; // real progress is required
    if (now_ms < gate.when_ms) return false; // a backwards clock never unlocks
    return now_ms - gate.when_ms >= min_interval_ms;
}

inline void note_refresh(RefreshGate& gate, long long done,
                         unsigned long long now_ms) {
    gate.used = true;
    gate.bytes = done;
    gate.when_ms = now_ms;
}

// A run refreshes at most this many times even when every gate check passes.
inline constexpr int kMaxMidRunRefreshes = 8;

// ---- Refresh capture classification (interactive wait) --------------------
// A capture offered to a waiting refresh must look like the media, not a
// poster thumbnail or an HTML error page.
// Absolute floor: a response below this is never the file being refreshed.
inline constexpr long long kRefreshMinCaptureBytes = 64 * 1024;
// The relative check applies only when the expected file is large enough for
// a fraction to be meaningful; a 5% answer of a 2 GB file is still 100 MB.
inline constexpr long long kRefreshMinExpectedBytes = 1024 * 1024;
// Below this fraction of the expected size the answer is a "tiny response".
inline constexpr double kRefreshMinCaptureFraction = 0.05;

inline bool refresh_capture_too_small(long long capture_bytes,
                                      long long expected_bytes) {
    if (capture_bytes < kRefreshMinCaptureBytes) return true;
    if (expected_bytes >= kRefreshMinExpectedBytes &&
        double(capture_bytes) <
            double(expected_bytes) * kRefreshMinCaptureFraction)
        return true;
    return false;
}

// P1: drain when the buffer is full or the time bound elapsed.
inline bool should_drain(std::size_t pending_bytes,
                         unsigned long long ms_since_last_write) {
    if (pending_bytes == 0) return false;
    return pending_bytes >= kWriteCoalesceBytes ||
           ms_since_last_write >= kWriteDrainMs;
}

// P2: is it this worker's turn to run the group flusher?
inline bool group_commit_due(unsigned long long now_ms,
                             unsigned long long last_flush_ms) {
    return last_flush_ms == 0 || now_ms - last_flush_ms >= kGroupFlushIntervalMs;
}

// P2: a snapshot taken before the flush may only be persisted if no reset
// changed the plan epoch while the flush was in flight.
inline bool snapshot_still_current(unsigned long long snapshot_epoch,
                                   unsigned long long current_epoch) {
    return snapshot_epoch == current_epoch;
}

enum class PressureKind {
    none, expiry_403, busy_403, rate_limit_429, unavailable_503,
    overload_509, transport,
};

// Classification only; no request detail leaves this function.
// A refusal classified `wait_busy` is connection pressure (403-family and
// 429/503/509); a refusal classified `expired` is not. 410/419/440/498 are
// the same pressure class as 403: the server is refusing a connection.
inline PressureKind classify_pressure(int http_status, bool server_busy,
                                      bool expiry_class,
                                      unsigned long win32_error) {
    const bool refusal_family = http_status == 403 || http_status == 410 ||
                                http_status == 419 || http_status == 440 ||
                                http_status == 498;
    if (refusal_family)
        return (server_busy && !expiry_class) ? PressureKind::busy_403
                                             : PressureKind::expiry_403;
    if (http_status == 429) return PressureKind::rate_limit_429;
    if (http_status == 503) return PressureKind::unavailable_503;
    if (http_status == 509) return PressureKind::overload_509;
    if (win32_error != 0) return PressureKind::transport;
    return PressureKind::none;
}

// Session-only pressure history for one host. All fields are counts and
// timestamps, never request detail.
struct HostPressure {
    int configured = 0;  // user/host-rule ceiling for recovery
    int ceiling = 0;     // 0 = no override
    int transport_events = 0;
    int severe_events = 0;
    unsigned long long window_start = 0;
    unsigned long long last_event = 0;
    unsigned long long last_step = 0;
};

// Feed one event (or a periodic none event) and return the effective ceiling.
inline int apply_connection_event(HostPressure& state, int configured,
                                  int active, PressureKind kind,
                                  unsigned long long now_ms) {
    configured = std::max(1, configured);
    state.configured = configured;
    const bool pressure =
        kind != PressureKind::none && kind != PressureKind::expiry_403 &&
        active >= kPressureMinActiveConnections;
    if (!pressure) {
        // Recovery: one level after a quiet period, never above configured.
        if (state.ceiling > 0 && state.last_event != 0 &&
            now_ms - state.last_event >= kRecoveryStableMs &&
            now_ms - state.last_step >= kRecoveryStableMs) {
            ++state.ceiling;
            state.last_step = now_ms;
            if (state.ceiling >= configured) state.ceiling = 0;
        }
        return state.ceiling > 0
            ? std::min(state.ceiling, configured) : configured;
    }
    if (state.window_start == 0 ||
        now_ms - state.window_start > kPressureWindowMs) {
        state.window_start = now_ms;
        state.transport_events = 0;
        state.severe_events = 0;
    }
    state.last_event = now_ms;
    if (kind == PressureKind::transport) {
        ++state.transport_events;
        if (state.transport_events < kTransportPressureEvents)
            return state.ceiling > 0
                ? std::min(state.ceiling, configured) : configured;
    }
    if (kind == PressureKind::unavailable_503 ||
        kind == PressureKind::overload_509 ||
        kind == PressureKind::busy_403)
        ++state.severe_events;
    int effective = state.ceiling > 0
        ? std::min(state.ceiling, configured) : configured;
    if (state.last_step != 0 &&
        now_ms - state.last_step < kPressureCooldownMs)
        return effective;
    int floor = kPressureFloor;
    if (kind == PressureKind::rate_limit_429 ||
        ((kind == PressureKind::unavailable_503 ||
          kind == PressureKind::overload_509) &&
         state.severe_events >= 2))
        floor = 1;
    if (effective > floor) {
        --effective;
        state.ceiling = effective;
        state.last_step = now_ms;
    }
    return effective;
}

} // namespace download_tuning
