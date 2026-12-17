#pragma once

#include "dpi_scale.h"
#include <commctrl.h>
#include <algorithm>
#include <vector>

// Fixed dialogs are designed in 96-DPI *client* units. Keep the original
// control rectangles (including hidden pages) so moving between monitors
// never compounds rounding or depends on the currently visible tab.
namespace dialog_layout {

struct Control {
    HWND handle;
    RECT bounds;
    std::vector<int> columns;
    bool bold;
};

struct Layout {
    int width, height, initial_dpi;
    std::vector<Control> controls;
    HFONT regular = nullptr, bold = nullptr;
    ~Layout() {
        if (regular) DeleteObject(regular);
        if (bold) DeleteObject(bold);
    }
};

inline HFONT make_font(int dpi, bool bold) {
    return CreateFontW(-MulDiv(8, dpi, 72), 0, 0, 0, bold ? FW_BOLD : FW_NORMAL,
        FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS,
        CLIP_DEFAULT_PRECIS, DEFAULT_QUALITY, DEFAULT_PITCH | FF_SWISS, L"Tahoma");
}

inline void arrange(HWND dialog, Layout& layout, int dpi, RECT anchor,
                    bool center) {
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    if (!GetMonitorInfoW(MonitorFromRect(&anchor, MONITOR_DEFAULTTONEAREST),
                         &monitor)) return;
    const RECT work = monitor.rcWork;
    RECT frame{};
    AdjustWindowRectExForDpi(&frame, GetWindowLongW(dialog, GWL_STYLE), FALSE,
                             GetWindowLongW(dialog, GWL_EXSTYLE), dpi);
    const int border_x = frame.right - frame.left;
    const int border_y = frame.bottom - frame.top;
    // On a small work area reduce the entire layout together, rather than
    // clipping the footer or shrinking only the containing window.
    const int scale = (std::max)(1, (std::min)({dpi,
        int((work.right - work.left - border_x) * 96 / layout.width),
        int((work.bottom - work.top - border_y) * 96 / layout.height)}));
    const int width = px_at(layout.width, scale) + border_x;
    const int height = px_at(layout.height, scale) + border_y;
    LONG x = anchor.left, y = anchor.top;
    if (center) {
        x += (anchor.right - anchor.left - width) / 2;
        y += (anchor.bottom - anchor.top - height) / 3;
    }
    x = (std::max)(work.left, (std::min)(x, work.right - width));
    y = (std::max)(work.top, (std::min)(y, work.bottom - height));
    SetWindowPos(dialog, nullptr, x, y, width, height,
                 SWP_NOACTIVATE | SWP_NOZORDER);
    auto scaled = [&](int n) { return MulDiv(n, scale, layout.initial_dpi); };
    HFONT regular = make_font(scale, false), bold = nullptr;
    for (const auto& control : layout.controls) {
        HWND child = control.handle;
        if (GetParent(child) != dialog) continue;
        if (control.bold && !bold) bold = make_font(scale, true);
        HFONT font = control.bold ? bold : regular;
        if (!font) font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        SendMessageW(child, WM_SETFONT, reinterpret_cast<WPARAM>(font), FALSE);
        const auto& r = control.bounds;
        SetWindowPos(child, nullptr, scaled(r.left), scaled(r.top),
                     scaled(r.right) - scaled(r.left),
                     scaled(r.bottom) - scaled(r.top),
                     SWP_NOACTIVATE | SWP_NOZORDER);
        for (size_t i = 0; i < control.columns.size(); ++i)
            ListView_SetColumnWidth(child, int(i), scaled(control.columns[i]));
    }
    if (layout.regular) DeleteObject(layout.regular);
    if (layout.bold) DeleteObject(layout.bold);
    layout.regular = regular;
    layout.bold = bold;
    RedrawWindow(dialog, nullptr, nullptr, RDW_INVALIDATE | RDW_ALLCHILDREN |
                                          RDW_ERASE | RDW_FRAME);
}

inline LRESULT CALLBACK on_message(HWND dialog, UINT msg, WPARAM w, LPARAM l,
                                   UINT_PTR id, DWORD_PTR data) {
    auto* layout = reinterpret_cast<Layout*>(data);
    if (msg == WM_DPICHANGED && l) {
        arrange(dialog, *layout, LOWORD(w), *reinterpret_cast<RECT*>(l), false);
        return 0;
    }
    if (msg == WM_NCDESTROY) {
        RemoveWindowSubclass(dialog, on_message, id);
        delete layout;
    }
    return DefSubclassProc(dialog, msg, w, l);
}

inline void fit(HWND dialog, HWND parent, int width, int height,
                int control_dpi = 0) {
    const int dpi = dpi_for_window(dialog);
    auto* layout = new Layout{width, height, control_dpi ? control_dpi : dpi, {}};
    // Only direct children: the combo edit, list header, etc. are positioned
    // by their owning common control.
    for (HWND child = GetWindow(dialog, GW_CHILD); child;
         child = GetWindow(child, GW_HWNDNEXT)) {
        Control control{child, {}, {}, false};
        if (!GetWindowRect(child, &control.bounds)) continue;
        wchar_t name[64]{};
        GetClassNameW(child, name, 64);
        if (!_wcsicmp(name, L"ComboBox"))
            SendMessageW(child, CB_GETDROPPEDCONTROLRECT, 0,
                         reinterpret_cast<LPARAM>(&control.bounds));
        MapWindowPoints(nullptr, dialog, reinterpret_cast<POINT*>(&control.bounds), 2);
        if (!_wcsicmp(name, WC_LISTVIEWW)) {
            const int count = Header_GetItemCount(ListView_GetHeader(child));
            for (int i = 0; i < count; ++i)
                control.columns.push_back(ListView_GetColumnWidth(child, i));
        }
        HFONT font = reinterpret_cast<HFONT>(SendMessageW(child, WM_GETFONT, 0, 0));
        LOGFONTW info{};
        control.bold = font && GetObjectW(font, sizeof(info), &info) &&
                       info.lfWeight >= FW_BOLD;
        layout->controls.push_back(control);
    }
    if (!SetWindowSubclass(dialog, on_message, 1, reinterpret_cast<DWORD_PTR>(layout))) {
        delete layout;
        return;
    }
    RECT anchor{};
    if (!parent || !GetWindowRect(parent, &anchor)) GetWindowRect(dialog, &anchor);
    arrange(dialog, *layout, dpi, anchor, parent != nullptr);
}

} // namespace dialog_layout
