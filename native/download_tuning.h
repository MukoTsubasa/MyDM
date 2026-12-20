// Download transfer tuning: named constants and the pure policy decisions
// shared by the worker pool, the UI update path, the connect loop and the
// session connection-pressure tracker. Keeping the decisions here lets the
// fixture tests exercise them without Windows.
#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>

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
inline PressureKind classify_pressure(int http_status, bool server_busy,
                                      bool expiry_class,
                                      unsigned long win32_error) {
    if (http_status == 403)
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
