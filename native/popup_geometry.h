#pragma once

#include <algorithm>

// Pure placement math for the download-complete popups. Header-only and
// Win32-free so the tests can compile and exercise it on its own.
//
// The popup is designed at 96 DPI (480 x 265 client units). Every dimension
// is scaled with the *per-monitor* DPI of the owner, then centered in that
// monitor's work area. Additional popups are offset symmetrically around the
// center (alternating sign per ring) so a stack stays around the middle
// instead of marching off the bottom-right corner, and every result is
// clamped to the work area -- including negative-coordinate monitors.
namespace popup_geometry {

struct WorkArea {
    int left, top, right, bottom;
};

struct Placement {
    int x, y, width, height;
};

inline int scale(int logical, int dpi) {
    return dpi > 0 ? (logical * dpi + 48) / 96 : logical;
}

inline Placement completion_popup(WorkArea work, int dpi, int stacked) {
    if (dpi <= 0) dpi = 96;
    const int width = scale(480, dpi);
    const int height = scale(265, dpi);
    const int step = scale(18, dpi);
    int x = work.left + (work.right - work.left - width) / 2;
    int y = work.top + (work.bottom - work.top - height) / 2;
    if (stacked > 0) {
        const int ring = (stacked + 1) / 2;
        const int sign = (stacked % 2) ? -1 : 1;
        x += sign * ring * step;
        y += sign * ring * step;
    }
    x = (std::max)(work.left, (std::min)(x, work.right - width));
    y = (std::max)(work.top, (std::min)(y, work.bottom - height));
    return {x, y, width, height};
}

}  // namespace popup_geometry
