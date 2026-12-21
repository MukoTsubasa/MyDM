// Startup recovery of an interrupted refresh restart swap.
//
// A restart swap commits a replacement job first, then deletes the old job and
// its partial.  The journal is a few native_settings keys; this header holds
// the pure decision so it can be tested without Windows or SQLite.
#pragma once

namespace refresh_swap {

inline constexpr const char* kOldKey = "refresh_swap_old";
inline constexpr const char* kNewKey = "refresh_swap_new";
inline constexpr const char* kPhaseKey = "refresh_swap_phase";

enum class Recovery {
    none,    // no journal
    drop,    // no committed replacement: keep the old job untouched
    finish,  // the replacement exists: finish deleting the old job/partial
};

// old_exists/new_exists refer to the two journaled job rows.
inline Recovery recover(bool old_exists, bool new_exists) {
    if (!old_exists && !new_exists) return Recovery::none;
    if (!new_exists) return Recovery::drop;  // replacement never committed
    return Recovery::finish;                // committed: finish the cleanup
}

inline const char* recovery_text(Recovery value) {
    switch (value) {
    case Recovery::none: return "none";
    case Recovery::drop: return "drop";
    case Recovery::finish: return "finish";
    }
    return "none";
}

}  // namespace refresh_swap
