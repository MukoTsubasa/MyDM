#pragma once

// Supported HMENU owner drawing: no undocumented uxtheme ordinals or UAH
// messages. The menu contents and command IDs remain owned by main.cpp.
#include <windows.h>
#include <cwctype>
#include <memory>
#include <string>
#include <unordered_map>

namespace native_theme_menus {

struct Item {
    std::wstring text;
    bool top = false;
    bool separator = false;
    bool submenu = false;
    bool radio = false;
};

inline std::unordered_map<std::wstring, std::unique_ptr<Item>>& items() {
    static std::unordered_map<std::wstring, std::unique_ptr<Item>> cache;
    return cache;
}

inline Item* intern(const std::wstring& text, bool top, bool separator,
                    bool submenu, bool radio) {
    std::wstring key = std::to_wstring(top) + L":" +
        std::to_wstring(separator) + L":" + std::to_wstring(submenu) +
        L":" + std::to_wstring(radio) + L":" + text;
    auto& cache = items();
    auto found = cache.find(key);
    if (found != cache.end()) return found->second.get();
    auto value = std::make_unique<Item>();
    *value = {text, top, separator, submenu, radio};
    Item* result = value.get();
    cache.emplace(std::move(key), std::move(value));
    return result;
}

inline HBRUSH menu_background(bool dark, bool top) {
    struct Brushes {
        HBRUSH dark_top = CreateSolidBrush(RGB(0x1d, 0x1d, 0x1d));
        HBRUSH dark_popup = CreateSolidBrush(RGB(0x30, 0x30, 0x30));
        HBRUSH light_top = CreateSolidBrush(RGB(0xef, 0xef, 0xef));
        HBRUSH light_popup = CreateSolidBrush(RGB(0xe4, 0xe4, 0xe4));
        ~Brushes() {
            DeleteObject(dark_top);
            DeleteObject(dark_popup);
            DeleteObject(light_top);
            DeleteObject(light_popup);
        }
    };
    static Brushes brushes;
    return dark ? (top ? brushes.dark_top : brushes.dark_popup) :
                  (top ? brushes.light_top : brushes.light_popup);
}

inline void prepare(HMENU menu, bool dark, bool top = false) {
    if (!menu) return;
    MENUINFO info{};
    info.cbSize = sizeof(info);
    info.fMask = MIM_BACKGROUND;
    info.hbrBack = menu_background(dark, top);
    SetMenuInfo(menu, &info);
    int count = GetMenuItemCount(menu);
    for (int position = 0; position < count; ++position) {
        wchar_t text[512]{};
        MENUITEMINFOW item{};
        item.cbSize = sizeof(item);
        item.fMask = MIIM_FTYPE | MIIM_STRING | MIIM_SUBMENU | MIIM_DATA;
        item.dwTypeData = text;
        item.cch = 511;
        if (!GetMenuItemInfoW(menu, position, TRUE, &item)) continue;
        HMENU nested = item.hSubMenu;
        if (!(item.fType & MFT_OWNERDRAW)) {
            const bool separator = (item.fType & MFT_SEPARATOR) != 0;
            const bool radio = (item.fType & MFT_RADIOCHECK) != 0;
            Item* label = intern(text, top, separator, nested != nullptr, radio);
            item.fMask = MIIM_FTYPE | MIIM_DATA;
            item.fType = MFT_OWNERDRAW | (radio ? MFT_RADIOCHECK : 0);
            item.dwItemData = reinterpret_cast<ULONG_PTR>(label);
            SetMenuItemInfoW(menu, position, TRUE, &item);
        }
        if (nested) prepare(nested, dark);
    }
}

inline bool measure(HWND window, MEASUREITEMSTRUCT* measure, HFONT font) {
    if (!measure || measure->CtlType != ODT_MENU || !measure->itemData)
        return false;
    const auto* item = reinterpret_cast<const Item*>(measure->itemData);
    if (item->separator) {
        measure->itemWidth = 24;
        measure->itemHeight = 8;
        return true;
    }
    HDC dc = GetDC(window);
    SIZE size{};
    if (dc) {
        HGDIOBJ previous = font ? SelectObject(dc, font) : nullptr;
        GetTextExtentPoint32W(dc, item->text.c_str(),
                              static_cast<int>(item->text.size()), &size);
        if (previous) SelectObject(dc, previous);
        ReleaseDC(window, dc);
    }
    // Windows adds the popup's check gutter and its own framing. The
    // measured area leaves room for a checkmark and submenu arrow.
    measure->itemWidth = size.cx + (item->top ? 18 : 46);
    measure->itemHeight = item->top ? 22 : 23;
    return true;
}

inline bool draw(const DRAWITEMSTRUCT* draw, bool dark, HFONT font) {
    if (!draw || draw->CtlType != ODT_MENU || !draw->itemData) return false;
    const auto* item = reinterpret_cast<const Item*>(draw->itemData);
    const bool highlighted = (draw->itemState & (ODS_HOTLIGHT | ODS_SELECTED)) != 0;
    const bool disabled = (draw->itemState & (ODS_DISABLED | ODS_GRAYED)) != 0;
    COLORREF background = dark
        ? (highlighted ? (item->top ? RGB(0x30, 0x30, 0x30) :
                                      RGB(0x3d, 0x3d, 0x3d)) :
                         (item->top ? RGB(0x1d, 0x1d, 0x1d) :
                                      RGB(0x30, 0x30, 0x30)))
        : (highlighted ? RGB(0xd8, 0xd8, 0xd8) :
                         (item->top ? RGB(0xef, 0xef, 0xef) :
                                      RGB(0xe4, 0xe4, 0xe4)));
    HBRUSH brush = CreateSolidBrush(background);
    FillRect(draw->hDC, &draw->rcItem, brush);
    DeleteObject(brush);
    if (item->separator) {
        RECT line = draw->rcItem;
        line.left += 9;
        line.right -= 9;
        line.top = (line.top + line.bottom) / 2;
        line.bottom = line.top + 1;
        HBRUSH edge = CreateSolidBrush(dark ? RGB(0x45, 0x45, 0x45) :
                                              RGB(0xcf, 0xcf, 0xcf));
        FillRect(draw->hDC, &line, edge);
        DeleteObject(edge);
        return true;
    }
    SetBkMode(draw->hDC, TRANSPARENT);
    SetTextColor(draw->hDC, disabled
        ? (dark ? RGB(0x66, 0x66, 0x66) : RGB(0xa3, 0xa3, 0xa3))
        : (dark ? RGB(0xee, 0xee, 0xee) : RGB(0x1e, 0x1e, 0x1e)));
    HGDIOBJ previous = font ? SelectObject(draw->hDC, font) : nullptr;
    RECT label = draw->rcItem;
    label.left += item->top ? 8 : 26;
    label.right -= item->submenu ? 20 : 8;
    DrawTextW(draw->hDC, item->text.c_str(), -1, &label,
              DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    if (!item->top && (draw->itemState & ODS_CHECKED)) {
        RECT mark = draw->rcItem;
        mark.left += 5;
        mark.right = mark.left + 17;
        DrawTextW(draw->hDC, item->radio ? L"\x2022" : L"\x2713",
                  -1, &mark, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    }
    if (item->submenu && !item->top) {
        RECT arrow = draw->rcItem;
        arrow.left = arrow.right - 19;
        DrawTextW(draw->hDC, L"\x25b8", -1, &arrow,
                  DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    }
    if (previous) SelectObject(draw->hDC, previous);
    return true;
}

inline LRESULT mnemonic(WPARAM key, HMENU menu) {
    wchar_t sought = static_cast<wchar_t>(towlower(LOWORD(key)));
    for (int position = 0, count = GetMenuItemCount(menu);
         position < count; ++position) {
        MENUITEMINFOW info{};
        info.cbSize = sizeof(info);
        info.fMask = MIIM_DATA | MIIM_STATE | MIIM_SUBMENU;
        if (!GetMenuItemInfoW(menu, position, TRUE, &info) ||
            (info.fState & (MFS_DISABLED | MFS_GRAYED)) ||
            !info.dwItemData) continue;
        const auto* item = reinterpret_cast<const Item*>(info.dwItemData);
        if (item->separator || item->text.empty()) continue;
        // The live Python menu entries do not embed '&' accelerators. Keep
        // first-letter selection when the Win32 labels become owner-drawn.
        if (towlower(item->text.front()) == sought)
            return MAKELRESULT(position,
                               info.hSubMenu ? MNC_SELECT : MNC_EXECUTE);
    }
    return MAKELRESULT(0, MNC_IGNORE);
}

} // namespace native_theme_menus
