#pragma once

// Theme the native preview's independent Win32 dialogs without depending on
// App or the installed Python UI. app/theme.py remains the palette authority.
// Supported GDI painting handles the client area and push buttons; the
// optional Windows common-control theme names are only best-effort.
#include <windows.h>
#include <commctrl.h>
#include <cwchar>

namespace native_theme_controls {

struct Colors {
    COLORREF bg, header, row, toolbar, hover, edge, fg, muted, disabled;
    COLORREF selected, blue;
};

inline Colors palette(bool dark) {
    return dark
        ? Colors{RGB(0x22, 0x22, 0x22), RGB(0x1d, 0x1d, 0x1d),
                 RGB(0x25, 0x25, 0x25), RGB(0x30, 0x30, 0x30),
                 RGB(0x3d, 0x3d, 0x3d), RGB(0x45, 0x45, 0x45),
                 RGB(0xee, 0xee, 0xee), RGB(0xaa, 0xaa, 0xaa),
                 RGB(0x66, 0x66, 0x66), RGB(0x2f, 0x6f, 0xb5),
                 RGB(0x4a, 0x9a, 0xd6)}
        : Colors{RGB(0xf8, 0xf8, 0xf8), RGB(0xef, 0xef, 0xef),
                 RGB(0xff, 0xff, 0xff), RGB(0xe4, 0xe4, 0xe4),
                 RGB(0xd8, 0xd8, 0xd8), RGB(0xcf, 0xcf, 0xcf),
                 RGB(0x1e, 0x1e, 0x1e), RGB(0x5e, 0x5e, 0x5e),
                 RGB(0xa3, 0xa3, 0xa3), RGB(0x2b, 0x74, 0xc7),
                 RGB(0x23, 0x74, 0xb8)};
}

struct State {
    bool dark = true;
    bool header_surface = false;
    Colors colors{};
    HBRUSH bg = nullptr, row = nullptr, edge = nullptr;
    State(bool use_dark, bool header)
        : dark(use_dark), header_surface(header),
          colors(palette(use_dark)) {
        bg = CreateSolidBrush(header ? colors.header : colors.bg);
        row = CreateSolidBrush(colors.row);
        edge = CreateSolidBrush(colors.edge);
    }
    ~State() {
        if (bg) DeleteObject(bg);
        if (row) DeleteObject(row);
        if (edge) DeleteObject(edge);
    }
};

inline bool current_dark(HWND window) {
    for (HWND cursor = window; cursor;
         cursor = GetParent(cursor)) {
        HANDLE value = GetPropW(cursor, L"MyDMThemeDark");
        if (value)
            return reinterpret_cast<UINT_PTR>(value) == 2;
    }
    return true; // New isolated preview starts in Python's default dark mode.
}

inline void optional_os_theme(HWND hwnd, bool dark) {
    HMODULE dwm = LoadLibraryW(L"dwmapi.dll");
    if (dwm) {
        using SetAttribute = HRESULT(WINAPI*)(HWND, DWORD, LPCVOID, DWORD);
        auto set = reinterpret_cast<SetAttribute>(
            GetProcAddress(dwm, "DwmSetWindowAttribute"));
        if (set) {
            BOOL value = dark ? TRUE : FALSE;
            if (set(hwnd, 20, &value, sizeof(value)) != S_OK)
                set(hwnd, 19, &value, sizeof(value));
        }
        FreeLibrary(dwm);
    }
}

// Flat 1px control frame: replace the 2px sunken WS_EX_CLIENTEDGE (the
// white 3D box around edits and lists) with a single EDGE-colored border
// that follows the active palette. The control keeps a real non-client
// area via WS_BORDER, so its own client painting never covers the frame.
inline LRESULT CALLBACK flat_border_proc(HWND hwnd, UINT message,
                                         WPARAM wparam, LPARAM lparam,
                                         UINT_PTR id, DWORD_PTR) {
    if (message == WM_NCDESTROY) {
        RemoveWindowSubclass(hwnd, flat_border_proc, id);
        return DefSubclassProc(hwnd, message, wparam, lparam);
    }
    LRESULT result = DefSubclassProc(hwnd, message, wparam, lparam);
    if (message != WM_NCPAINT) return result;
    RECT window{};
    if (!GetWindowRect(hwnd, &window)) return result;
    OffsetRect(&window, -window.left, -window.top);
    HDC dc = GetWindowDC(hwnd);
    if (!dc) return result;
    HBRUSH edge = CreateSolidBrush(palette(current_dark(hwnd)).edge);
    FrameRect(dc, &window, edge);
    DeleteObject(edge);
    ReleaseDC(hwnd, dc);
    return result;
}

inline void make_control_border_flat(HWND control) {
    if (!control || !IsWindow(control)) return;
    LONG_PTR ex = GetWindowLongPtrW(control, GWL_EXSTYLE);
    if (!(ex & WS_EX_CLIENTEDGE)) return;  // already flat / never edged
    LONG_PTR style = GetWindowLongPtrW(control, GWL_STYLE);
    SetWindowLongPtrW(control, GWL_EXSTYLE, ex & ~LONG_PTR(WS_EX_CLIENTEDGE));
    SetWindowLongPtrW(control, GWL_STYLE, style | WS_BORDER);
    if (!SetWindowSubclass(control, flat_border_proc, 3, 0)) return;
    SetWindowPos(control, nullptr, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE |
                     SWP_FRAMECHANGED);
    RedrawWindow(control, nullptr, nullptr, RDW_FRAME | RDW_INVALIDATE);
}

// Flat SysTabControl32 painting: dialog-BG pane, toolbar-colored inactive
// tabs, and the guide's 2px blue accent on the selected tab (treated as
// the reference appearance per the user). This replaces only the Win32
// tab's white themed pane/header surfaces.
inline void paint_flat_tab(HWND tab, HDC dc, const Colors& colors) {
    RECT client{};
    GetClientRect(tab, &client);
    HBRUSH bg = CreateSolidBrush(colors.bg);
    HBRUSH toolbar = CreateSolidBrush(colors.toolbar);
    HBRUSH edge = CreateSolidBrush(colors.edge);
    HBRUSH accent = CreateSolidBrush(colors.blue);
    FillRect(dc, &client, bg);
    RECT pane = client;
    TabCtrl_AdjustRect(tab, FALSE, &pane);
    if (pane.top < pane.bottom && pane.left < pane.right) {
        FillRect(dc, &pane, bg);
        FrameRect(dc, &pane, edge);
    }
    HFONT font = reinterpret_cast<HFONT>(SendMessageW(tab, WM_GETFONT, 0, 0));
    HGDIOBJ old_font = font ? SelectObject(dc, font) : nullptr;
    SetBkMode(dc, TRANSPARENT);
    const int selected = TabCtrl_GetCurSel(tab);
    for (int i = 0, count = TabCtrl_GetItemCount(tab); i < count; ++i) {
        RECT item{};
        if (!TabCtrl_GetItemRect(tab, i, &item)) continue;
        bool active = i == selected;
        FillRect(dc, &item, active ? bg : toolbar);
        FrameRect(dc, &item, edge);
        if (active && item.bottom > item.top) {
            RECT open_bottom{item.left + 1, item.bottom - 1,
                             item.right - 1, item.bottom};
            FillRect(dc, &open_bottom, bg);
            if (item.bottom - item.top > 2) {
                RECT top_bar{item.left, item.top, item.right, item.top + 2};
                FillRect(dc, &top_bar, accent);
            }
        }
        wchar_t label[128]{};
        TCITEMW info{};
        info.mask = TCIF_TEXT;
        info.pszText = label;
        info.cchTextMax = 128;
        TabCtrl_GetItem(tab, i, &info);
        SetTextColor(dc, active ? colors.fg : colors.muted);
        DrawTextW(dc, label, -1, &item,
                  DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        if (active && GetFocus() == tab) {
            RECT focus = item;
            InflateRect(&focus, -3, -3);
            DrawFocusRect(dc, &focus);
        }
    }
    if (old_font) SelectObject(dc, old_font);
    DeleteObject(bg);
    DeleteObject(toolbar);
    DeleteObject(edge);
    DeleteObject(accent);
}

inline LRESULT CALLBACK flat_tab_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                      LPARAM lparam, UINT_PTR id,
                                      DWORD_PTR) {
    if (msg == WM_NCDESTROY) {
        RemoveWindowSubclass(hwnd, flat_tab_proc, id);
    } else if (msg == WM_ERASEBKGND) {
        RECT client{};
        GetClientRect(hwnd, &client);
        HBRUSH bg = CreateSolidBrush(palette(current_dark(hwnd)).bg);
        FillRect(reinterpret_cast<HDC>(wparam), &client, bg);
        DeleteObject(bg);
        return TRUE;
    } else if (msg == WM_PAINT) {
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(hwnd, &paint);
        paint_flat_tab(hwnd, dc, palette(current_dark(hwnd)));
        EndPaint(hwnd, &paint);
        return 0;
    }
    return DefSubclassProc(hwnd, msg, wparam, lparam);
}

// Dialog list headers: SysHeader32's NM_CUSTOMDRAW is addressed to its
// parent ListView and not reliably forwarded to the dialog, so subclass
// the header itself (same approach as the main window header) and paint
// the toolbar surface with edge separators. Data is the dialog HWND;
// colors come from its theme State prop (palette fallback).
inline LRESULT CALLBACK dialog_header_proc(HWND hwnd, UINT message,
                                           WPARAM wparam, LPARAM lparam,
                                           UINT_PTR id, DWORD_PTR data) {
    auto* dialog = reinterpret_cast<HWND>(data);
    if (message == WM_NCDESTROY) {
        RemoveWindowSubclass(hwnd, dialog_header_proc, id);
        return DefSubclassProc(hwnd, message, wparam, lparam);
    }
    if (message == WM_ERASEBKGND) return 1;
    if (message == WM_SIZE) InvalidateRect(hwnd, nullptr, FALSE);
    if (message == WM_PAINT && GetCapture() != hwnd) {
        auto* state = dialog
            ? reinterpret_cast<State*>(GetPropW(dialog, L"MyDMThemeState"))
            : nullptr;
        Colors colors = state ? state->colors
                              : palette(current_dark(dialog));
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(hwnd, &paint);
        if (!dc) return 0;
        RECT area{};
        GetClientRect(hwnd, &area);
        HBRUSH toolbar = CreateSolidBrush(colors.toolbar);
        HBRUSH hover = CreateSolidBrush(colors.hover);
        HBRUSH edge = CreateSolidBrush(colors.edge);
        FillRect(dc, &area, toolbar);
        HFONT font = reinterpret_cast<HFONT>(
            SendMessageW(hwnd, WM_GETFONT, 0, 0));
        HGDIOBJ old_font = font ? SelectObject(dc, font) : nullptr;
        SetBkMode(dc, TRANSPARENT);
        SetTextColor(dc, colors.fg);
        POINT cursor{};
        bool have_cursor =
            GetCursorPos(&cursor) && ScreenToClient(hwnd, &cursor);
        const int count = Header_GetItemCount(hwnd);
        for (int i = 0; i < count; ++i) {
            RECT item_rect{};
            if (!Header_GetItemRect(hwnd, i, &item_rect)) continue;
            bool hot = have_cursor && cursor.x >= item_rect.left &&
                       cursor.x < item_rect.right &&
                       cursor.y >= item_rect.top &&
                       cursor.y < item_rect.bottom;
            FillRect(dc, &item_rect, hot ? hover : toolbar);
            wchar_t text[256]{};
            HDITEMW item{};
            item.mask = HDI_TEXT;
            item.pszText = text;
            item.cchTextMax = 256;
            if (Header_GetItem(hwnd, i, &item)) {
                RECT label = item_rect;
                label.left += 6;
                label.right -= 6;
                DrawTextW(dc, text, -1, &label,
                          DT_LEFT | DT_VCENTER | DT_SINGLELINE |
                              DT_END_ELLIPSIS);
            }
            RECT separator{item_rect.right - 1, item_rect.top,
                           item_rect.right, item_rect.bottom};
            FillRect(dc, &separator, edge);
        }
        if (area.bottom > area.top) {
            RECT line{area.left, area.bottom - 1, area.right, area.bottom};
            FillRect(dc, &line, edge);
        }
        if (old_font) SelectObject(dc, old_font);
        DeleteObject(edge);
        DeleteObject(hover);
        DeleteObject(toolbar);
        EndPaint(hwnd, &paint);
        return 0;
    }
    return DefSubclassProc(hwnd, message, wparam, lparam);
}

inline void theme_children(HWND root, bool dark, const Colors& colors) {
    struct ChildContext { bool dark; Colors colors; HWND root; }
        context{dark, colors, root};
    EnumChildWindows(root, [](HWND child, LPARAM argument) -> BOOL {
        const auto* context = reinterpret_cast<const ChildContext*>(argument);
        wchar_t klass[64]{};
        GetClassNameW(child, klass, 64);
        if (_wcsicmp(klass, WC_LISTVIEWW) == 0) {
            ListView_SetBkColor(child, context->colors.row);
            ListView_SetTextBkColor(child, context->colors.row);
            ListView_SetTextColor(child, context->colors.fg);
        } else if (_wcsicmp(klass, WC_TREEVIEWW) == 0) {
            TreeView_SetBkColor(child, context->colors.row);
            TreeView_SetTextColor(child, context->colors.fg);
            TreeView_SetLineColor(child, context->colors.edge);
        }
        // SetWindowTheme is supported, but dark theme class names are not
        // guaranteed across OS releases. Our own colors remain authoritative.
        static HMODULE ux = LoadLibraryW(L"uxtheme.dll");
        if (ux) {
            using SetTheme = HRESULT(WINAPI*)(HWND, LPCWSTR, LPCWSTR);
            auto set = reinterpret_cast<SetTheme>(
                GetProcAddress(ux, "SetWindowTheme"));
            if (set && _wcsicmp(klass, WC_TABCONTROLW) == 0) {
                set(child, L"", L"");
            } else if (set && _wcsicmp(klass, L"Button") == 0) {
                DWORD type = static_cast<DWORD>(
                    GetWindowLongPtrW(child, GWL_STYLE)) & BS_TYPEMASK;
                bool check_or_group = type == BS_AUTOCHECKBOX ||
                    type == BS_CHECKBOX || type == BS_AUTO3STATE ||
                    type == BS_3STATE || type == BS_AUTORADIOBUTTON ||
                    type == BS_RADIOBUTTON || type == BS_GROUPBOX;
                set(child, check_or_group ? L"" :
                    context->dark ? L"DarkMode_CFD" : L"Explorer", nullptr);
            } else if (set && (_wcsicmp(klass, WC_LISTVIEWW) == 0 ||
                               _wcsicmp(klass, WC_TREEVIEWW) == 0 ||
                               _wcsicmp(klass, L"ComboBox") == 0 ||
                               _wcsicmp(klass, L"Edit") == 0)) {
                set(child, context->dark &&
                    _wcsicmp(klass, L"ComboBox") == 0 ? L"DarkMode_CFD" :
                    context->dark ? L"DarkMode_Explorer" : L"Explorer",
                    nullptr);
            }
        }
        if (_wcsicmp(klass, L"Edit") == 0 ||
            _wcsicmp(klass, WC_LISTVIEWW) == 0 ||
            _wcsicmp(klass, WC_TREEVIEWW) == 0)
            make_control_border_flat(child);
        if (_wcsicmp(klass, WC_TABCONTROLW) == 0) {
            SetWindowSubclass(child, flat_tab_proc, 2, 0);
            InvalidateRect(child, nullptr, TRUE);
        }
        if (_wcsicmp(klass, WC_HEADERW) == 0) {
            SetWindowSubclass(child, dialog_header_proc, 9,
                              reinterpret_cast<DWORD_PTR>(context->root));
            InvalidateRect(child, nullptr, FALSE);
        }
        return TRUE;
    }, reinterpret_cast<LPARAM>(&context));
}

inline bool draw_button(const State& state, const DRAWITEMSTRUCT* draw) {
    if (!draw || draw->CtlType != ODT_BUTTON || !draw->hwndItem) return false;
    const bool enabled = !(draw->itemState & ODS_DISABLED);
    const bool pressed = (draw->itemState & ODS_SELECTED) != 0;
    const bool hot = (draw->itemState & ODS_HOTLIGHT) != 0;
    const bool accent = GetPropW(draw->hwndItem, L"MyDMAccentButton") != nullptr;
    COLORREF fill = !enabled ? state.colors.header :
        pressed ? state.colors.selected :
        hot && !accent ? state.colors.hover :
        accent ? state.colors.blue : state.colors.toolbar;
    HBRUSH face = CreateSolidBrush(fill);
    FillRect(draw->hDC, &draw->rcItem, face);
    DeleteObject(face);
    if (accent && enabled) {
        HBRUSH border = CreateSolidBrush(state.colors.blue);
        FrameRect(draw->hDC, &draw->rcItem, border);
        DeleteObject(border);
    } else {
        FrameRect(draw->hDC, &draw->rcItem, state.edge);
    }
    wchar_t text[256]{};
    GetWindowTextW(draw->hwndItem, text, 256);
    RECT area = draw->rcItem;
    InflateRect(&area, -5, -2);
    SetBkMode(draw->hDC, TRANSPARENT);
    SetTextColor(draw->hDC, !enabled ? state.colors.disabled :
                 accent && !pressed ? RGB(255, 255, 255) : state.colors.fg);
    HFONT font = reinterpret_cast<HFONT>(SendMessageW(draw->hwndItem,
                                                      WM_GETFONT, 0, 0));
    HGDIOBJ original = font ? SelectObject(draw->hDC, font) : nullptr;
    DrawTextW(draw->hDC, text, -1, &area,
              DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    if (original) SelectObject(draw->hDC, original);
    if (draw->itemState & ODS_FOCUS) {
        RECT focus = draw->rcItem;
        InflateRect(&focus, -3, -3);
        DrawFocusRect(draw->hDC, &focus);
    }
    return true;
}

inline LRESULT CALLBACK dialog_subclass(HWND hwnd, UINT msg, WPARAM wparam,
                                        LPARAM lparam, UINT_PTR id,
                                        DWORD_PTR reference) {
    auto* state = reinterpret_cast<State*>(reference);
    if (msg == WM_NCDESTROY) {
        RemoveWindowSubclass(hwnd, dialog_subclass, id);
        RemovePropW(hwnd, L"MyDMThemeDark");
        RemovePropW(hwnd, L"MyDMThemeState");
        delete state;
        return DefSubclassProc(hwnd, msg, wparam, lparam);
    }
    if (msg == WM_ERASEBKGND) {
        RECT area{};
        GetClientRect(hwnd, &area);
        FillRect(reinterpret_cast<HDC>(wparam), &area, state->bg);
        return TRUE;
    }
    if (msg == WM_CTLCOLORSTATIC || msg == WM_CTLCOLORBTN ||
        msg == WM_CTLCOLOREDIT || msg == WM_CTLCOLORLISTBOX ||
        msg == WM_CTLCOLORDLG) {
        HDC dc = reinterpret_cast<HDC>(wparam);
        const bool field = msg == WM_CTLCOLOREDIT ||
                           msg == WM_CTLCOLORLISTBOX;
        SetTextColor(dc, state->colors.fg);
        SetBkColor(dc, field ? state->colors.row :
            state->header_surface ? state->colors.header : state->colors.bg);
        return reinterpret_cast<LRESULT>(field ? state->row : state->bg);
    }
    if (msg == WM_DRAWITEM &&
        draw_button(*state, reinterpret_cast<DRAWITEMSTRUCT*>(lparam)))
        return TRUE;
    if (msg == WM_NOTIFY) {
        auto* notice = reinterpret_cast<NMHDR*>(lparam);
        if (notice && notice->code == NM_CUSTOMDRAW) {
            wchar_t klass[64]{};
            GetClassNameW(notice->hwndFrom, klass, 64);
            if (_wcsicmp(klass, WC_HEADERW) == 0) {
                auto* draw = reinterpret_cast<NMCUSTOMDRAW*>(lparam);
                if (draw->dwDrawStage == CDDS_PREPAINT) {
                    RECT area{};
                    GetClientRect(notice->hwndFrom, &area);
                    HBRUSH brush = CreateSolidBrush(state->colors.toolbar);
                    FillRect(draw->hdc, &area, brush);
                    DeleteObject(brush);
                    return CDRF_NOTIFYITEMDRAW;
                }
                if (draw->dwDrawStage == CDDS_ITEMPREPAINT) {
                    HBRUSH brush = CreateSolidBrush(
                        (draw->uItemState & CDIS_HOT) ?
                        state->colors.hover : state->colors.toolbar);
                    FillRect(draw->hdc, &draw->rc, brush);
                    DeleteObject(brush);
                    wchar_t text[256]{};
                    HDITEMW item{};
                    item.mask = HDI_TEXT;
                    item.pszText = text;
                    item.cchTextMax = 256;
                    Header_GetItem(notice->hwndFrom,
                                   static_cast<int>(draw->dwItemSpec), &item);
                    RECT label = draw->rc;
                    label.left += 6;
                    SetBkMode(draw->hdc, TRANSPARENT);
                    SetTextColor(draw->hdc, state->colors.fg);
                    DrawTextW(draw->hdc, text, -1, &label,
                              DT_LEFT | DT_VCENTER | DT_SINGLELINE |
                              DT_END_ELLIPSIS);
                    return CDRF_SKIPDEFAULT;
                }
            }
            if (_wcsicmp(klass, WC_TREEVIEWW) == 0) {
                auto* draw = reinterpret_cast<NMTVCUSTOMDRAW*>(lparam);
                if (draw->nmcd.dwDrawStage == CDDS_PREPAINT)
                    return CDRF_NOTIFYITEMDRAW;
                if (draw->nmcd.dwDrawStage == CDDS_ITEMPREPAINT) {
                    bool selected = (draw->nmcd.uItemState & CDIS_SELECTED) != 0;
                    draw->clrText = selected ? RGB(255, 255, 255) :
                                    state->colors.fg;
                    draw->clrTextBk = selected ? state->colors.selected :
                                      state->colors.row;
                    return CDRF_NEWFONT;
                }
            }
            if (_wcsicmp(klass, WC_LISTVIEWW) == 0) {
                auto* draw = reinterpret_cast<NMLVCUSTOMDRAW*>(lparam);
                if (draw->nmcd.dwDrawStage == CDDS_PREPAINT)
                    return CDRF_NOTIFYITEMDRAW;
                if (draw->nmcd.dwDrawStage == CDDS_ITEMPREPAINT) {
                    // Themed report views can mark every painted item as
                    // CDIS_SELECTED. Query the actual row, as in the main list.
                    int row = static_cast<int>(draw->nmcd.dwItemSpec);
                    bool selected = ListView_GetItemState(
                        notice->hwndFrom, row, LVIS_SELECTED) != 0;
                    draw->nmcd.uItemState &= ~CDIS_SELECTED;
                    draw->clrText = selected ? RGB(255, 255, 255) :
                                    state->colors.fg;
                    draw->clrTextBk = selected ? state->colors.selected :
                                      state->colors.row;
                    return CDRF_NEWFONT | CDRF_NOTIFYPOSTPAINT;
                }
                if (draw->nmcd.dwDrawStage == CDDS_ITEMPOSTPAINT) {
                    // Thin 1px row divider matching the structural edge.
                    RECT line = draw->nmcd.rc;
                    line.top = line.bottom - 1;
                    HBRUSH edge = CreateSolidBrush(state->colors.edge);
                    FillRect(draw->nmcd.hdc, &line, edge);
                    DeleteObject(edge);
                    return CDRF_DODEFAULT;
                }
            }
        }
    }
    return DefSubclassProc(hwnd, msg, wparam, lparam);
}

inline void apply(HWND hwnd, bool dark, bool header_surface = false) {
    if (!hwnd || !IsWindow(hwnd)) return;
    auto* previous = reinterpret_cast<State*>(
        GetPropW(hwnd, L"MyDMThemeState"));
    if (previous) {
        RemoveWindowSubclass(hwnd, dialog_subclass, 1);
        RemovePropW(hwnd, L"MyDMThemeState");
        delete previous;
    }
    auto* state = new State(dark, header_surface);
    if (!SetWindowSubclass(hwnd, dialog_subclass, 1,
                           reinterpret_cast<DWORD_PTR>(state))) {
        delete state;
        return;
    }
    SetPropW(hwnd, L"MyDMThemeState", reinterpret_cast<HANDLE>(state));
    SetPropW(hwnd, L"MyDMThemeDark",
             reinterpret_cast<HANDLE>(dark ? UINT_PTR(2) : UINT_PTR(1)));
    optional_os_theme(hwnd, dark);
    // Only push buttons are owner-drawn. Checkbox and radio-button semantics
    // remain with Windows, including keyboard navigation and BM_GETCHECK.
    EnumChildWindows(hwnd, [](HWND child, LPARAM) -> BOOL {
        wchar_t klass[64]{};
        GetClassNameW(child, klass, 64);
        if (_wcsicmp(klass, L"Button") != 0) return TRUE;
        LONG_PTR style = GetWindowLongPtrW(child, GWL_STYLE);
        DWORD type = static_cast<DWORD>(style) & BS_TYPEMASK;
        if (type == BS_DEFPUSHBUTTON)
            SetPropW(child, L"MyDMAccentButton",
                     reinterpret_cast<HANDLE>(1));
        if (type == BS_PUSHBUTTON || type == BS_DEFPUSHBUTTON)
            SetWindowLongPtrW(child, GWL_STYLE,
                              (style & ~LONG_PTR(BS_TYPEMASK)) | BS_OWNERDRAW);
        return TRUE;
    }, 0);
    theme_children(hwnd, dark, state->colors);
    RedrawWindow(hwnd, nullptr, nullptr,
                 RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_FRAME);
}

} // namespace native_theme_controls
