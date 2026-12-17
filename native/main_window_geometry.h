#pragma once

#include "dpi_scale.h"
#include <algorithm>

namespace main_window_geometry {

constexpr DWORD style = WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN;

// Tk's client includes its 22-unit menu. Our menu is non-client, so
// subtract it once before adding the native frame and menu metrics.
inline SIZE outer_size(int width_px, int height_px, int dpi) {
    RECT frame{0, 0, width_px, height_px - px_at(22, dpi)};
    AdjustWindowRectExForDpi(&frame, style, TRUE, 0, dpi);
    return {frame.right - frame.left, frame.bottom - frame.top};
}

inline SIZE minimum(int dpi) {
    return outer_size(px_at(620, dpi), px_at(330, dpi), dpi);
}

inline RECT placement(RECT work, int dpi) {
    auto px = [dpi](int v) { return px_at(v, dpi); };
    int width = work.right - work.left, height = work.bottom - work.top;
    SIZE size = outer_size(std::clamp(width - px(40), px(620), px(875)),
                           std::clamp(height - px(80), px(330), px(465)), dpi);
    int x = work.left + (width - size.cx) / 2;
    int y = work.top + (height - size.cy) / 2;
    return {x, y, x + size.cx, y + size.cy};
}

} // namespace main_window_geometry
