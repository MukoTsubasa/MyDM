# MyDM Win32 C++ Dual-Theme Implementation Guide (`main.cpp`)

This guide translates the unified flat **Dark** and **White (Light)** themes from `mydm_original_preview.html` into native Win32 C++ changes for `main.cpp`. Note that the uploaded `main.cpp` was truncated around the pipe helpers, so this guide provides self-contained drop-in structures and window procedure handlers that integrate cleanly with your existing `App`, `apply_theme(App*)`, `add_link_proc`, `done_proc`, and `WndProc`.

---

## 1. Unified 5-Tone Win32 Palette & GDI Brushes

Replace the minimal `Palette` struct and `palette_for(bool dark)` in `main.cpp` with the full 5-tone hierarchy and cached `HBRUSH` resources so `WM_CTLCOLOR*`, `NM_CUSTOMDRAW`, and owner-drawn controls share exact colors without leaking GDI handles.

```cpp
struct ThemeColors {
    COLORREF bg;           // Primary window & dialog canvas (#222222 / #f8f8f8)
    COLORREF header_bg;    // Titlebar, menubar, toolbar, status bar (#1d1d1d / #efefef)
    COLORREF row_bg;       // TreeView, ListView even rows, Edit/Combo surfaces (#252525 / #ffffff)
    COLORREF row_odd;      // ListView alternating odd rows (#292929 / #f4f5f7)
    COLORREF toolbar_bg;   // Headers, buttons, menus (#303030 / #e4e4e4)
    COLORREF hover_bg;     // Hover states (#3d3d3d / #d8d8d8)
    COLORREF edge;         // 1px structural borders & dividers (#454545 / #cfcfcf)
    COLORREF fg;           // Primary text (#eeeeee / #1e1e1e)
    COLORREF muted;        // Secondary labels & status text (#aaaaaa / #5e5e5e)
    COLORREF disabled_fg;  // Disabled text & icons (#666666 / #a3a3a3)
    COLORREF accent;       // Completed indicator (#69c977 / #2e8b57)
    COLORREF blue;         // Primary action button & progress fill (#4a9ad6 / #2374b8)
    COLORREF selected;     // Active selection (#2f6fb5 / #2b74c7)
};

inline ThemeColors get_theme_colors(bool dark) {
    if (dark) {
        return {
            RGB(0x22, 0x22, 0x22), // bg
            RGB(0x1d, 0x1d, 0x1d), // header_bg
            RGB(0x25, 0x25, 0x25), // row_bg
            RGB(0x29, 0x29, 0x29), // row_odd
            RGB(0x30, 0x30, 0x30), // toolbar_bg
            RGB(0x3d, 0x3d, 0x3d), // hover_bg
            RGB(0x45, 0x45, 0x45), // edge
            RGB(0xee, 0xee, 0xee), // fg
            RGB(0xaa, 0xaa, 0xaa), // muted
            RGB(0x66, 0x66, 0x66), // disabled_fg
            RGB(0x69, 0xc9, 0x77), // accent
            RGB(0x4a, 0x9a, 0xd6), // blue
            RGB(0x2f, 0x6f, 0xb5), // selected
        };
    }
    return {
        RGB(0xf8, 0xf8, 0xf8), // bg
        RGB(0xef, 0xef, 0xef), // header_bg
        RGB(0xff, 0xff, 0xff), // row_bg
        RGB(0xf4, 0xf5, 0xf7), // row_odd
        RGB(0xe4, 0xe4, 0xe4), // toolbar_bg
        RGB(0xd8, 0xd8, 0xd8), // hover_bg
        RGB(0xcf, 0xcf, 0xcf), // edge
        RGB(0x1e, 0x1e, 0x1e), // fg
        RGB(0x5e, 0x5e, 0x5e), // muted
        RGB(0xa3, 0xa3, 0xa3), // disabled_fg
        RGB(0x2e, 0x8b, 0x57), // accent
        RGB(0x23, 0x74, 0xb8), // blue
        RGB(0x2b, 0x74, 0xc7), // selected
    };
}

struct ThemeBrushes {
    HBRUSH bg = nullptr;
    HBRUSH header_bg = nullptr;
    HBRUSH row_bg = nullptr;
    HBRUSH toolbar_bg = nullptr;
    HBRUSH edge = nullptr;

    void rebuild(const ThemeColors& c) {
        destroy();
        bg = CreateSolidBrush(c.bg);
        header_bg = CreateSolidBrush(c.header_bg);
        row_bg = CreateSolidBrush(c.row_bg);
        toolbar_bg = CreateSolidBrush(c.toolbar_bg);
        edge = CreateSolidBrush(c.edge);
    }
    void destroy() {
        for (HBRUSH* b : {&bg, &header_bg, &row_bg, &toolbar_bg, &edge}) {
            if (*b) { DeleteObject(*b); *b = nullptr; }
        }
    }
    ~ThemeBrushes() { destroy(); }
};
```

Add `ThemeBrushes brushes;` to `struct App` (replacing `HBRUSH bg_brush = nullptr;`).

---

## 2. Applying the Theme Across Windows, Common Controls & Scrollbars (`apply_theme`)

Win32 common controls (`SysListView32`, `SysTreeView32`, `SysHeader32`, and child scrollbars) default to light system visual styles unless explicitly themed via `SetWindowTheme` (`#include <uxtheme.h>`, link `uxtheme.lib`).

```cpp
#include <uxtheme.h>
#pragma comment(lib, "uxtheme.lib")

void apply_window_theme_recursive(HWND hwnd, bool dark) {
    BOOL use_dark = dark ? TRUE : FALSE;
    if (DwmSetWindowAttribute(hwnd, 20, &use_dark, sizeof(use_dark)) != S_OK)
        DwmSetWindowAttribute(hwnd, 19, &use_dark, sizeof(use_dark));

    // Enables dark scrollbars & dark common-control chrome on Windows 10 1903+ / 11
    SetWindowTheme(hwnd, dark ? L"DarkMode_Explorer" : L"Explorer", nullptr);
    EnumChildWindows(hwnd, [](HWND child, LPARAM lp) -> BOOL {
        bool is_dark = lp != 0;
        wchar_t cls[64]{};
        GetClassNameW(child, cls, 64);
        if (_wcsicmp(cls, L"Button") == 0 || _wcsicmp(cls, L"ComboBox") == 0) {
            SetWindowTheme(child, is_dark ? L"DarkMode_CFD" : L"Explorer", nullptr);
        } else {
            SetWindowTheme(child, is_dark ? L"DarkMode_Explorer" : L"Explorer", nullptr);
        }
        return TRUE;
    }, dark ? 1 : 0);
}

void apply_theme(App* app) {
    if (!app || !app->window) return;
    ThemeColors c = get_theme_colors(app->dark_theme);
    app->brushes.rebuild(c);

    apply_window_theme_recursive(app->window, app->dark_theme);

    if (app->list) {
        ListView_SetBkColor(app->list, c.row_bg);
        ListView_SetTextBkColor(app->list, c.row_bg);
        ListView_SetTextColor(app->list, c.fg);
        if (HWND header = ListView_GetHeader(app->list)) {
            SetWindowTheme(header, L"", L""); // Disable 3D theme so NM_CUSTOMDRAW paints flat headers
        }
    }
    if (app->tree) {
        TreeView_SetBkColor(app->tree, c.row_bg);
        TreeView_SetTextColor(app->tree, c.fg);
        TreeView_SetLineColor(app->tree, c.edge);
    }

    // Apply to any open modeless dialogs (Add URL, Grabber, Progress, Completion)
    if (app->add_dialog_window && IsWindow(app->add_dialog_window)) {
        apply_window_theme_recursive(app->add_dialog_window, app->dark_theme);
        InvalidateRect(app->add_dialog_window, nullptr, TRUE);
    }
    if (app->grabber_window && IsWindow(app->grabber_window)) {
        apply_window_theme_recursive(app->grabber_window, app->dark_theme);
        InvalidateRect(app->grabber_window, nullptr, TRUE);
    }
    for (HWND popup : app->done_windows) {
        if (IsWindow(popup)) {
            apply_window_theme_recursive(popup, app->dark_theme);
            InvalidateRect(popup, nullptr, TRUE);
        }
    }

    // Persist preference in native_settings
    Store native(app->native_path);
    native.set_setting("theme", app->dark_theme ? L"dark" : L"light");

    RedrawWindow(app->window, nullptr, nullptr,
                 RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW);
}
```

---

## 3. Handling `WM_CTLCOLOR*` & `WM_ERASEBKGND` in Window Procedures

Add a shared helper called from your main `WndProc`, `add_link_proc`, and `done_proc` so static labels, read-only fields, edit boxes, and dialog canvases match the active theme:

```cpp
INT_PTR handle_ctl_color(App* app, UINT msg, WPARAM wparam, LPARAM lparam, bool header_surface = false) {
    if (!app) return 0;
    HDC hdc = reinterpret_cast<HDC>(wparam);
    HWND ctrl = reinterpret_cast<HWND>(lparam);
    ThemeColors c = get_theme_colors(app->dark_theme);

    if (msg == WM_CTLCOLOREDIT || msg == WM_CTLCOLORLISTBOX) {
        SetTextColor(hdc, c.fg);
        SetBkColor(hdc, c.row_bg);
        return reinterpret_cast<INT_PTR>(app->brushes.row_bg);
    }
    if (msg == WM_CTLCOLORSTATIC || msg == WM_CTLCOLORBTN || msg == WM_CTLCOLORDLG) {
        bool is_status_or_search = (ctrl == app->status || ctrl == app->search_label);
        COLORREF surface = (header_surface || is_status_or_search) ? c.header_bg : c.bg;
        HBRUSH brush = (header_surface || is_status_or_search) ? app->brushes.header_bg : app->brushes.bg;
        SetTextColor(hdc, is_status_or_search ? c.muted : c.fg);
        SetBkColor(hdc, surface);
        return reinterpret_cast<INT_PTR>(brush);
    }
    return 0;
}
```

In `add_link_proc` and `done_proc`:
* Handle `WM_ERASEBKGND` by filling `rc` with `state->app->brushes.bg` and returning `1`.
* Forward `WM_CTLCOLORSTATIC`, `WM_CTLCOLOREDIT`, `WM_CTLCOLORLISTBOX`, and `WM_CTLCOLORBTN` to `handle_ctl_color(state->app, msg, wparam, lparam)`.

---

## 4. Custom-Drawing Flat ListView Rows, Selected State & Flat Column Headers (`WM_NOTIFY`)

To reproduce the alternating row striping (`ROW_BG` / `ROW_ODD`), `#2f6fb5` / `#2b74c7` active selection bar, and flat `#303030` / `#e4e4e4` column headers with `1px` `BG` dividers from `mydm_original_preview.html`, handle `NM_CUSTOMDRAW` in `WndProc`:

```cpp
LRESULT handle_listview_custom_draw(App* app, LPNMLVCUSTOMDRAW cd) {
    ThemeColors c = get_theme_colors(app->dark_theme);
    switch (cd->nmcd.dwDrawStage) {
        case CDDS_PREPAINT:
            return CDRF_NOTIFYITEMDRAW;
        case CDDS_ITEMPREPAINT: {
            int row = static_cast<int>(cd->nmcd.dwItemSpec);
            bool is_selected = ListView_GetItemState(app->list, row, LVIS_SELECTED) != 0;
            if (is_selected) {
                cd->clrText = RGB(0xff, 0xff, 0xff);
                cd->clrTextBk = c.selected;
            } else {
                cd->clrText = c.fg;
                cd->clrTextBk = (row % 2 == 1) ? c.row_odd : c.row_bg;
            }
            return CDRF_NEWFONT;
        }
    }
    return CDRF_DODEFAULT;
}

LRESULT handle_header_custom_draw(App* app, LPNMCUSTOMDRAW cd) {
    ThemeColors c = get_theme_colors(app->dark_theme);
    switch (cd->dwDrawStage) {
        case CDDS_PREPAINT:
            return CDRF_NOTIFYITEMDRAW;
        case CDDS_ITEMPREPAINT: {
            bool hot = (cd->uItemState & CDIS_HOT) != 0;
            HBRUSH fill = hot ? CreateSolidBrush(c.hover_bg) : app->brushes.toolbar_bg;
            FillRect(cd->hdc, &cd->rc, fill);
            if (hot) DeleteObject(fill);

            // 1px vertical separator matching window BG
            RECT sep = {cd->rc.right - 1, cd->rc.top, cd->rc.right, cd->rc.bottom};
            FillRect(cd->hdc, &sep, app->brushes.bg);

            wchar_t text[128]{};
            HDITEMW hdi{};
            hdi.mask = HDI_TEXT;
            hdi.pszText = text;
            hdi.cchTextMax = 128;
            Header_GetItem(cd->hdr.hwndFrom, static_cast<int>(cd->dwItemSpec), &hdi);

            RECT text_rc = cd->rc;
            text_rc.left += 6;
            text_rc.right -= 6;
            SetBkMode(cd->hdc, TRANSPARENT);
            SetTextColor(cd->hdc, c.fg);
            SelectObject(cd->hdc, ui_font(true));
            DrawTextW(cd->hdc, text, -1, &text_rc, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
            return CDRF_SKIPDEFAULT;
        }
    }
    return CDRF_DODEFAULT;
}
```

In your `WM_NOTIFY` switch:
* When `nmhdr->hwndFrom == app->list && nmhdr->code == NM_CUSTOMDRAW`, return `handle_listview_custom_draw(app, reinterpret_cast<LPNMLVCUSTOMDRAW>(lparam))`.
* When `nmhdr->hwndFrom == ListView_GetHeader(app->list) && nmhdr->code == NM_CUSTOMDRAW`, return `handle_header_custom_draw(app, reinterpret_cast<LPNMCUSTOMDRAW>(lparam))`.

---

## 5. Optically Balanced Dual-Tone Toolbar Icons via GDI+

If your toolbar buttons or custom toolbar strip render vector glyphs via GDI+ (`#include <gdiplus.h>`, link `gdiplus.lib`), use the exact `48×48` logical coordinates and theme-calibrated ink colors (`ICON_COLORS`) with `16%` translucent fills (`alpha = 41`) and `HEADER_BG` cutouts:

```cpp
struct ToolbarIconPalette {
    COLORREF add, resume, stop, stop_all, del, clear_done;
    COLORREF options, scheduler, start_queue, stop_queue, grabber, friend_icon;
    COLORREF cutout; // HEADER_BG (#1d1d1d dark / #efefef light)
};

inline ToolbarIconPalette get_icon_palette(bool dark) {
    if (dark) {
        return {
            RGB(0x69, 0xc9, 0x77), RGB(0x4a, 0x9a, 0xd6), RGB(0x9c, 0xa4, 0xaf),
            RGB(0x9c, 0xa4, 0xaf), RGB(0xdc, 0x6b, 0x72), RGB(0xdc, 0x6b, 0x72),
            RGB(0xaa, 0x91, 0xcb), RGB(0xd9, 0xac, 0x48), RGB(0x5c, 0xaa, 0xcc),
            RGB(0x5c, 0xaa, 0xcc), RGB(0xb8, 0x96, 0xca), RGB(0xd2, 0x90, 0xae),
            RGB(0x1d, 0x1d, 0x1d)
        };
    }
    return {
        RGB(0x2e, 0x8b, 0x57), RGB(0x23, 0x74, 0xb8), RGB(0x63, 0x6b, 0x75),
        RGB(0x63, 0x6b, 0x75), RGB(0xc4, 0x45, 0x4d), RGB(0xc4, 0x45, 0x4d),
        RGB(0x7a, 0x5c, 0xa3), RGB(0xb5, 0x83, 0x1d), RGB(0x2f, 0x7f, 0xa3),
        RGB(0x2f, 0x7f, 0xa3), RGB(0x8a, 0x5e, 0xa3), RGB(0xb8, 0x5c, 0x86),
        RGB(0xef, 0xef, 0xef)
    };
}
```

When rendering a `30×30` (scaled by DPI) icon in GDI+:
1. Set `graphics.SetSmoothingMode(Gdiplus::SmoothingModeHighQuality)` and `graphics.ScaleTransform(px / 48.0f, px / 48.0f)`.
2. Create `Gdiplus::Pen inkPen(Gdiplus::Color(255, GetRValue(ink), GetGValue(ink), GetBValue(ink)), 2.4f)` with `LineCapRound` and `LineJoinRound`.
3. Create `Gdiplus::SolidBrush tintBrush(Gdiplus::Color(41, GetRValue(ink), GetGValue(ink), GetBValue(ink)))` (`~16%` opacity) and `Gdiplus::SolidBrush cutoutBrush(Gdiplus::Color(255, GetRValue(cutout), GetGValue(cutout), GetBValue(cutout)))`.
4. Use the standardized `9..39` optical bounding box coordinates (`circle(24, 24, 15)` for Add/Resume/Stop, `13..35` lid + `16..32` body for Delete/Delete C..., `10.5..31.5` & `16.5..37.5` stacked cards with `cutoutBrush` knockouts for Start/Stop Queue).

---

## 6. Startup Persistence & `ID_THEME_DARK` Toggle Wiring

1. **On Startup** (when initializing `App` from `Store native(app.native_path)`):
   ```cpp
   std::wstring saved_theme = native.setting("theme");
   app.dark_theme = (saved_theme != L"light"); // Dark is default
   ```
2. **In `WM_COMMAND` (`case ID_THEME_DARK:`)**:
   ```cpp
   app->dark_theme = !app->dark_theme;
   CheckMenuItem(GetMenu(hwnd), ID_THEME_DARK,
                 MF_BYCOMMAND | (app->dark_theme ? MF_CHECKED : MF_UNCHECKED));
   apply_theme(app);
   ```
3. **In `ui_dialogs.h` / `ui_dialogs2.h`**: Pass `app->dark_theme` into `show_duplicate_dialog`, `show_file_info_dialog`, `show_progress_dialog`, and `DropTargetWindow` so secondary modals and progress windows apply the same `ThemeColors` and `DWMWA_USE_IMMERSIVE_DARK_MODE` flag.