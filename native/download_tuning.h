// Download transfer tuning: named constants and the pure policy decisions
// shared by the worker pool, the UI update path and the connect loop. Keeping
// the decisions here lets the fixture tests exercise them without Windows.
#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>

namespace download_tuning {

// H1: one FlushFileBuffers per job per interval instead of one per worker per
// 400 ms checkpoint. Pause, handoff, finish and shutdown still force a flush.
inline constexpr unsigned long long kGroupFlushIntervalMs = 2000;
// H2/H3: coalesce network chunks into large sequential writes. The redirect
// layer hands us 64 KiB reads; 1 MiB keeps the shared plan mutex held for far
// fewer seek+write pairs while bounding per-worker memory.
inline constexpr std::size_t kWriteCoalesceBytes = 1u << 20;
// H4: never steal a tail smaller than this, nor one worth less than a few
// seconds at the current per-worker rate, and rate-limit splits per job.
inline constexpr long long kMinSplitBytes = 256 * 1024;
inline constexpr double kSplitSecondsOfWork = 4.0;
inline constexpr unsigned long long kSplitIntervalMs = 3000;
// H5: captured/CDN jobs default to this many connections per host; a session
// step-down lowers it when the host answers 403/429/503 or resets.
inline constexpr int kCapturedConnectionCeiling = 4;
// H6: a failed connect that moved bytes reconnects immediately. Independent
// bound so progress cannot keep the loop alive forever.
inline constexpr int kProgressReconnects = 8;
// H7: at most one WM_UPDATED post per interval, app-wide.
inline constexpr unsigned long long kUiUpdateCoalesceMs = 500;

// H4: is a donor tail worth stealing? remaining is in bytes and rate is this
// worker's recent bytes/second (0 when unknown, which falls back to the floor).
inline bool split_worthwhile(long long remaining, double per_worker_bytes_per_sec) {
    long long floor = kMinSplitBytes;
    if (per_worker_bytes_per_sec > 0.0) {
        const double seconds = per_worker_bytes_per_sec * kSplitSecondsOfWork;
        if (seconds >= double(floor))
            floor = static_cast<long long>(seconds);
    }
    return remaining >= floor;
}

// H4: at most one split per interval. last_split_ms == 0 means none yet.
inline bool split_allowed_now(unsigned long long now_ms,
                              unsigned long long last_split_ms) {
    return last_split_ms == 0 ||
           now_ms - last_split_ms >= kSplitIntervalMs;
}

// H5: effective per-host ceiling. Manual jobs keep their configured count;
// captured jobs are capped, and the session step-down can only lower it.
inline int connection_ceiling(int configured, int adaptive, bool captured) {
    int limit = std::max(1, configured);
    if (captured) limit = std::min(limit, kCapturedConnectionCeiling);
    if (adaptive > 0) limit = std::min(limit, adaptive);
    return std::max(1, limit);
}

// H5: one step down per pressured host, never below one connection.
inline int step_down_ceiling(int current) {
    return current > 1 ? current - 1 : 1;
}

// H5: statuses that mean "too many connections" rather than a broken link.
inline bool connection_pressure_status(int http_status) {
    return http_status == 403 || http_status == 429 || http_status == 503 ||
           http_status == 509;
}

} // namespace download_tuning
