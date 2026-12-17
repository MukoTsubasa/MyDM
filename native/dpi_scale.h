#pragma once

#include <windows.h>

// Logical (96-DPI) design units -> physical pixels, mirroring Python's
// _px() (app/main.py:1231-1233). At 96 DPI everything is the identity.
inline int dpi_system() {
    UINT dpi = GetDpiForSystem();
    return dpi ? int(dpi) : 96;
}
inline int dpi_for_window(HWND hwnd) {
    if (!hwnd) return dpi_system();
    UINT dpi = GetDpiForWindow(hwnd);
    return dpi ? int(dpi) : 96;
}
inline int px_at(int logical, int dpi) { return MulDiv(logical, dpi, 96); }
inline int px_for(HWND hwnd, int logical) {
    return px_at(logical, hwnd ? dpi_for_window(hwnd) : dpi_system());
}
// Icon pixel sizes snap like Python _icon_px: 16 / 20 / 24.
inline int icon_px_for_dpi(int dpi) {
    int scaled = int(dpi / 96.0 * 16 + 0.5);
    return scaled <= 16 ? 16 : scaled <= 20 ? 20 : 24;
}
