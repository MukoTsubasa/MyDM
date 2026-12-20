// Pure helpers for the opt-in download diagnostic trace (Phase 0). The
// Windows file/sampler plumbing lives in main.cpp; everything here is plain
// arithmetic so it can be compiled and tested without Windows.
#pragma once
#include <algorithm>
#include <cstdint>
#include <vector>

namespace download_trace {

struct Sample {
    unsigned long long tick_ms = 0;
    unsigned long long bytes = 0;
};

struct StallStats {
    int stalls = 0;                 // zero-byte windows >= threshold_ms
    unsigned long long stalled_ms = 0;  // total time in those windows
};

// A stall is a maximal run of samples with an unchanged byte counter whose
// duration is at least threshold_ms. One long stall counts once, not once per
// sample, so the summary is comparable across sample rates.
inline StallStats stall_stats(const std::vector<Sample>& samples,
                              unsigned long long threshold_ms = 500) {
    StallStats stats;
    if (samples.size() < 2) return stats;
    unsigned long long run_start = samples.front().tick_ms;
    unsigned long long last_bytes = samples.front().bytes;
    for (std::size_t i = 1; i < samples.size(); ++i) {
        if (samples[i].bytes == last_bytes) continue;
        const unsigned long long duration = samples[i].tick_ms - run_start;
        if (duration >= threshold_ms) {
            ++stats.stalls;
            stats.stalled_ms += duration;
        }
        run_start = samples[i].tick_ms;
        last_bytes = samples[i].bytes;
    }
    const unsigned long long tail = samples.back().tick_ms - run_start;
    if (tail >= threshold_ms) {
        ++stats.stalls;
        stats.stalled_ms += tail;
    }
    return stats;
}

// Nearest-rank percentile (p in [0,100]); empty input is 0.
inline unsigned long long percentile(std::vector<unsigned long long> values,
                                     double p) {
    if (values.empty()) return 0;
    std::sort(values.begin(), values.end());
    const double clamped = std::min(100.0, std::max(0.0, p));
    std::size_t rank = static_cast<std::size_t>(
        (clamped / 100.0) * double(values.size()) + 0.999999);
    if (rank == 0) rank = 1;
    if (rank > values.size()) rank = values.size();
    return values[rank - 1];
}

// Bytes per second; a zero or missing duration reports 0 rather than infinity.
inline double average_speed(unsigned long long bytes,
                            unsigned long long elapsed_ms) {
    if (elapsed_ms == 0) return 0.0;
    return double(bytes) * 1000.0 / double(elapsed_ms);
}

// Trace status classes. Index into a 7-slot counter: 1xx..5xx, network
// failure, no status. Never carries a URL, path or header value.
enum class StatusClass : int {
    none = 0, s1xx = 1, s2xx = 2, s3xx = 3, s4xx = 4, s5xx = 5, network = 6,
};

inline StatusClass classify_status(int http_status, unsigned long win32_error) {
    if (http_status >= 100 && http_status < 200) return StatusClass::s1xx;
    if (http_status >= 200 && http_status < 300) return StatusClass::s2xx;
    if (http_status >= 300 && http_status < 400) return StatusClass::s3xx;
    if (http_status >= 400 && http_status < 500) return StatusClass::s4xx;
    if (http_status >= 500 && http_status < 600) return StatusClass::s5xx;
    if (win32_error != 0) return StatusClass::network;
    return StatusClass::none;
}

inline const char* status_class_name(StatusClass value) {
    switch (value) {
        case StatusClass::s1xx: return "1xx";
        case StatusClass::s2xx: return "2xx";
        case StatusClass::s3xx: return "3xx";
        case StatusClass::s4xx: return "4xx";
        case StatusClass::s5xx: return "5xx";
        case StatusClass::network: return "net";
        case StatusClass::none:
        default: return "none";
    }
}

} // namespace download_trace
