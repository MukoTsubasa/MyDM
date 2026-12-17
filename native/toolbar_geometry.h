#pragma once

#include "dpi_scale.h"
#include <algorithm>

namespace toolbar_geometry {

// app/main.py _tool_button uses three physical pixels of pack padding
// on each side vertically. Only the tile scales with the toolbar setting.
inline int band(int dpi) { return px_at(60, dpi); }
inline int picker_width(int dpi) { return px_at(16, dpi); }
inline int tile_height(int dpi, double scale) {
    return std::min(band(dpi) - 6, px_at(int(54 * scale + 0.5), dpi));
}
inline int top(int dpi, double scale) {
    return (band(dpi) - tile_height(dpi, scale)) / 2;
}
inline int body_top(int dpi) {
    return band(dpi) + 1 + 4; // one-pixel separator, then body.pack(pady=4)
}

} // namespace toolbar_geometry
