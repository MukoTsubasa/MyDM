"""Pixel/state smoke tests for the separate preview's Win32 dialog theme."""

import collections
import ctypes
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
from ctypes import wintypes


ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#define UNICODE
#define _UNICODE
#include "native_theme_controls.h"
#include "native_theme_menus.h"
#include <cassert>
#include <utility>

LRESULT CALLBACK window_proc(HWND hwnd, UINT message, WPARAM w, LPARAM l) {
    return DefWindowProcW(hwnd, message, w, l);
}

COLORREF button_pixel(HWND parent, HWND button, UINT state) {
    HDC screen = GetDC(nullptr);
    HDC memory = CreateCompatibleDC(screen);
    HBITMAP bitmap = CreateCompatibleBitmap(screen, 90, 28);
    HGDIOBJ previous = SelectObject(memory, bitmap);
    RECT rectangle{0, 0, 90, 28};
    FillRect(memory, &rectangle,
             static_cast<HBRUSH>(GetStockObject(WHITE_BRUSH)));
    DRAWITEMSTRUCT draw{};
    draw.CtlType = ODT_BUTTON;
    draw.hwndItem = button;
    draw.hDC = memory;
    draw.rcItem = rectangle;
    draw.itemState = state;
    assert(SendMessageW(parent, WM_DRAWITEM, 101,
                        reinterpret_cast<LPARAM>(&draw)) == TRUE);
    COLORREF color = GetPixel(memory, 3, 3);
    SelectObject(memory, previous);
    DeleteObject(bitmap);
    DeleteDC(memory);
    ReleaseDC(nullptr, screen);
    return color;
}

COLORREF menu_pixel(native_theme_menus::Item* item, bool dark, UINT state) {
    HDC screen = GetDC(nullptr);
    HDC memory = CreateCompatibleDC(screen);
    HBITMAP bitmap = CreateCompatibleBitmap(screen, 130, 23);
    HGDIOBJ previous = SelectObject(memory, bitmap);
    DRAWITEMSTRUCT draw{};
    draw.CtlType = ODT_MENU;
    draw.hDC = memory;
    draw.rcItem = RECT{0, 0, 130, 23};
    draw.itemState = state;
    draw.itemData = reinterpret_cast<ULONG_PTR>(item);
    assert(native_theme_menus::draw(&draw, dark, nullptr));
    COLORREF color = GetPixel(memory, 2, 2);
    SelectObject(memory, previous);
    DeleteObject(bitmap);
    DeleteDC(memory);
    ReleaseDC(nullptr, screen);
    return color;
}

std::pair<COLORREF, COLORREF> tab_pixels(HWND tab, bool dark) {
    HDC screen = GetDC(nullptr);
    HDC memory = CreateCompatibleDC(screen);
    HBITMAP bitmap = CreateCompatibleBitmap(screen, 180, 140);
    HGDIOBJ previous = SelectObject(memory, bitmap);
    native_theme_controls::paint_flat_tab(tab, memory,
                                           native_theme_controls::palette(dark));
    RECT pane{0, 0, 180, 140};
    TabCtrl_AdjustRect(tab, FALSE, &pane);
    RECT first{};
    assert(TabCtrl_GetItemRect(tab, 0, &first));
    auto result = std::make_pair(GetPixel(memory, pane.left + 5,
                                          pane.top + 8),
                                 GetPixel(memory, first.left + 4,
                                          first.top + 4));
    SelectObject(memory, previous);
    DeleteObject(bitmap);
    DeleteDC(memory);
    ReleaseDC(nullptr, screen);
    return result;
}

COLORREF tab_accent_pixel(HWND tab, bool dark) {
    HDC screen = GetDC(nullptr);
    HDC memory = CreateCompatibleDC(screen);
    HBITMAP bitmap = CreateCompatibleBitmap(screen, 180, 140);
    HGDIOBJ previous = SelectObject(memory, bitmap);
    native_theme_controls::paint_flat_tab(tab, memory,
                                           native_theme_controls::palette(dark));
    RECT selected{};
    assert(TabCtrl_GetItemRect(tab, TabCtrl_GetCurSel(tab), &selected));
    COLORREF color = GetPixel(memory, selected.left + 5, selected.top + 1);
    SelectObject(memory, previous);
    DeleteObject(bitmap);
    DeleteDC(memory);
    ReleaseDC(nullptr, screen);
    return color;
}

int main() {
    INITCOMMONCONTROLSEX init{sizeof(init),
                               ICC_LISTVIEW_CLASSES | ICC_TREEVIEW_CLASSES |
                               ICC_TAB_CLASSES};
    assert(InitCommonControlsEx(&init));
    WNDCLASSW klass{};
    klass.lpfnWndProc = window_proc;
    klass.hInstance = GetModuleHandleW(nullptr);
    klass.lpszClassName = L"MyDMThemeHarness";
    assert(RegisterClassW(&klass));
    HWND dialog = CreateWindowW(klass.lpszClassName, L"Theme",
                                WS_OVERLAPPEDWINDOW, 10, 10, 450, 250,
                                nullptr, nullptr, klass.hInstance, nullptr);
    assert(dialog);
    HWND button = CreateWindowW(L"BUTTON", L"Apply",
                                WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON,
                                8, 8, 90, 28, dialog,
                                reinterpret_cast<HMENU>(101), klass.hInstance,
                                nullptr);
    HWND check = CreateWindowW(L"BUTTON", L"Keep",
                               WS_CHILD | WS_VISIBLE | BS_AUTOCHECKBOX,
                               8, 45, 90, 24, dialog,
                               reinterpret_cast<HMENU>(102), klass.hInstance,
                               nullptr);
    HWND list = CreateWindowW(WC_LISTVIEWW, L"", WS_CHILD | LVS_REPORT,
                              8, 80, 120, 90, dialog, nullptr, klass.hInstance,
                              nullptr);
    HWND tree = CreateWindowW(WC_TREEVIEWW, L"", WS_CHILD,
                              140, 80, 120, 90, dialog, nullptr, klass.hInstance,
                              nullptr);
    HWND tab = CreateWindowW(WC_TABCONTROLW, L"",
                             WS_CHILD | WS_VISIBLE | WS_TABSTOP, 270, 65,
                             160, 130, dialog, nullptr, klass.hInstance, nullptr);
    HWND group = CreateWindowW(L"BUTTON", L"Settings",
                               WS_CHILD | WS_VISIBLE | BS_GROUPBOX,
                               8, 180, 130, 35, dialog, nullptr,
                               klass.hInstance, nullptr);
    assert(button && check && list && tree && tab && group);
    TCITEMW item{};
    item.mask = TCIF_TEXT;
    item.pszText = const_cast<wchar_t*>(L"General");
    assert(TabCtrl_InsertItem(tab, 0, &item) == 0);
    item.pszText = const_cast<wchar_t*>(L"Files");
    assert(TabCtrl_InsertItem(tab, 1, &item) == 1);
    SendMessageW(check, BM_SETCHECK, BST_CHECKED, 0);
    native_theme_controls::apply(dialog, true);
    ShowWindow(dialog, SW_SHOWNOACTIVATE);
    UpdateWindow(tab);
    assert((GetWindowLongPtrW(button, GWL_STYLE) & BS_TYPEMASK) ==
           BS_OWNERDRAW);
    assert((GetWindowLongPtrW(check, GWL_STYLE) & BS_TYPEMASK) ==
           BS_AUTOCHECKBOX);
    assert((GetWindowLongPtrW(group, GWL_STYLE) & BS_TYPEMASK) ==
           BS_GROUPBOX);
    assert(SendMessageW(check, BM_GETCHECK, 0, 0) == BST_CHECKED);
    assert(native_theme_controls::current_dark(dialog));
    assert(ListView_GetBkColor(list) == RGB(0x25, 0x25, 0x25));
    assert(TreeView_GetBkColor(tree) == RGB(0x25, 0x25, 0x25));
    assert(button_pixel(dialog, button, 0) == RGB(0x30, 0x30, 0x30));
    assert(button_pixel(dialog, button, ODS_SELECTED) == RGB(0x2f, 0x6f, 0xb5));
    assert(tab_pixels(tab, true) ==
           std::make_pair(RGB(0x22, 0x22, 0x22), RGB(0x22, 0x22, 0x22)));
    assert(tab_accent_pixel(tab, true) == RGB(0x4a, 0x9a, 0xd6));
    TabCtrl_SetCurSel(tab, 1);
    assert(tab_pixels(tab, true) ==
           std::make_pair(RGB(0x22, 0x22, 0x22), RGB(0x30, 0x30, 0x30)));
    assert(tab_accent_pixel(tab, true) == RGB(0x4a, 0x9a, 0xd6));
    native_theme_controls::apply(dialog, false);
    assert(!native_theme_controls::current_dark(dialog));
    assert(ListView_GetBkColor(list) == RGB(0xff, 0xff, 0xff));
    assert(TreeView_GetBkColor(tree) == RGB(0xff, 0xff, 0xff));
    assert(button_pixel(dialog, button, 0) == RGB(0xe4, 0xe4, 0xe4));
    assert(button_pixel(dialog, button, ODS_SELECTED) == RGB(0x2b, 0x74, 0xc7));
    assert(SendMessageW(check, BM_GETCHECK, 0, 0) == BST_CHECKED);
    assert(tab_pixels(tab, false) ==
           std::make_pair(RGB(0xf8, 0xf8, 0xf8), RGB(0xe4, 0xe4, 0xe4)));
    assert(tab_accent_pixel(tab, false) == RGB(0x23, 0x74, 0xb8));
    HMENU root = CreateMenu();
    HMENU popup = CreatePopupMenu();
    AppendMenuW(popup, MF_STRING | MF_CHECKED, 201, L"Light mode");
    AppendMenuW(popup, MF_SEPARATOR, 0, nullptr);
    AppendMenuW(root, MF_POPUP, reinterpret_cast<UINT_PTR>(popup), L"View");
    native_theme_menus::prepare(root, true, true);
    MENUITEMINFOW info{};
    info.cbSize = sizeof(info);
    info.fMask = MIIM_FTYPE | MIIM_DATA | MIIM_STATE;
    assert(GetMenuItemInfoW(root, 0, TRUE, &info));
    assert(info.fType & MFT_OWNERDRAW);
    wchar_t view_text[64]{};
    GetMenuStringW(root, 0, view_text, 64, MF_BYPOSITION);
    assert(wcscmp(view_text, L"View") == 0);
    auto* label = reinterpret_cast<native_theme_menus::Item*>(info.dwItemData);
    assert(label && label->text == L"View" && label->top);
    assert(menu_pixel(label, true, 0) == RGB(0x1d, 0x1d, 0x1d));
    assert(menu_pixel(label, true, ODS_SELECTED) == RGB(0x30, 0x30, 0x30));
    info = MENUITEMINFOW{};
    info.cbSize = sizeof(info);
    info.fMask = MIIM_FTYPE | MIIM_DATA | MIIM_STATE;
    assert(GetMenuItemInfoW(popup, 0, TRUE, &info));
    assert(info.fType & MFT_OWNERDRAW);
    assert(info.fState & MFS_CHECKED);
    label = reinterpret_cast<native_theme_menus::Item*>(info.dwItemData);
    assert(label && label->text == L"Light mode" && !label->top);
    assert(menu_pixel(label, true, 0) == RGB(0x30, 0x30, 0x30));
    assert(menu_pixel(label, true, ODS_SELECTED) == RGB(0x3d, 0x3d, 0x3d));
    assert(menu_pixel(label, true, ODS_DISABLED) == RGB(0x30, 0x30, 0x30));
    assert(menu_pixel(label, false, 0) == RGB(0xe4, 0xe4, 0xe4));
    assert(menu_pixel(label, false, ODS_SELECTED) == RGB(0xd8, 0xd8, 0xd8));
    MEASUREITEMSTRUCT measure{};
    measure.CtlType = ODT_MENU;
    measure.itemData = reinterpret_cast<ULONG_PTR>(label);
    assert(native_theme_menus::measure(dialog, &measure, nullptr));
    assert(measure.itemWidth > 46 && measure.itemHeight == 23);
    info = MENUITEMINFOW{};
    info.cbSize = sizeof(info);
    info.fMask = MIIM_FTYPE | MIIM_DATA;
    assert(GetMenuItemInfoW(popup, 1, TRUE, &info));
    auto* separator = reinterpret_cast<native_theme_menus::Item*>(
        info.dwItemData);
    assert(separator && separator->separator);
    measure.itemData = info.dwItemData;
    assert(native_theme_menus::measure(dialog, &measure, nullptr));
    assert(measure.itemHeight == 8);
    AppendMenuW(popup, MF_STRING, 202, L"Dynamic queue");
    native_theme_menus::prepare(popup, false);
    info = MENUITEMINFOW{};
    info.cbSize = sizeof(info);
    info.fMask = MIIM_FTYPE | MIIM_DATA;
    assert(GetMenuItemInfoW(popup, 2, TRUE, &info));
    label = reinterpret_cast<native_theme_menus::Item*>(info.dwItemData);
    assert((info.fType & MFT_OWNERDRAW) && label->text == L"Dynamic queue");
    assert(HIWORD(native_theme_menus::mnemonic(L'd', popup)) == MNC_EXECUTE);
    assert(LOWORD(native_theme_menus::mnemonic(L'd', popup)) == 2);
    DestroyMenu(root);
    DestroyWindow(dialog);
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler required")
class NativeThemeControlsTests(unittest.TestCase):
    def test_dialog_theme_pixels_and_toggle(self):
        # Windows can hold the just-run exe briefly (scanner/image release).
        with tempfile.TemporaryDirectory(prefix="mydm-theme-",
                                         ignore_cleanup_errors=True) as folder:
            source = pathlib.Path(folder) / "theme.cpp"
            executable = pathlib.Path(folder) / "theme.exe"
            source.write_text(HARNESS, encoding="utf-8")
            build = subprocess.run(
                ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra",
                 "-Werror", "-Wno-unused-parameter", "-I", str(ROOT / "native"),
                 str(source), "-lcomctl32", "-lgdi32", "-luser32",
                 "-o", str(executable)],
                capture_output=True, text=True, timeout=180, check=False)
            self.assertEqual(build.returncode, 0,
                             build.stdout + build.stderr)
            run = subprocess.run([str(executable)], capture_output=True,
                                 text=True, timeout=30, check=False)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    @unittest.skipUnless(os.name == "nt" and
                         os.environ.get("MYDM_NATIVE_TEST_EXE"),
                         "set MYDM_NATIVE_TEST_EXE to a separate preview")
    def test_live_preview_menu_and_toolbar_surfaces(self):
        executable = os.environ["MYDM_NATIVE_TEST_EXE"]
        user = ctypes.WinDLL("user32", use_last_error=True)
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        user.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        user.FindWindowW.restype = wintypes.HWND
        user.FindWindowExW.argtypes = (
            wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        user.FindWindowExW.restype = wintypes.HWND
        user.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user.GetMenu.argtypes = (wintypes.HWND,)
        user.GetMenu.restype = wintypes.HMENU
        user.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user.GetDlgItem.restype = wintypes.HWND
        user.GetMenuBarInfo.argtypes = (
            wintypes.HWND, ctypes.c_long, ctypes.c_long, ctypes.c_void_p)
        user.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user.GetWindowLongPtrW.argtypes = (wintypes.HWND, ctypes.c_int)
        user.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user.IsWindow.argtypes = (wintypes.HWND,)
        user.IsWindow.restype = wintypes.BOOL
        user.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user.SendMessageW.restype = wintypes.LPARAM
        user.RedrawWindow.argtypes = (
            wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
        user.GetWindowDC.argtypes = (wintypes.HWND,)
        user.GetWindowDC.restype = wintypes.HDC
        user.GetDC.argtypes = (wintypes.HWND,)
        user.GetDC.restype = wintypes.HDC
        user.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
        user.GetPropW.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
        user.GetPropW.restype = ctypes.c_void_p
        user.PostMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        gdi.GetPixel.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
        gdi.GetPixel.restype = wintypes.DWORD

        class MenuBarInfo(ctypes.Structure):
            _fields_ = (("cbSize", wintypes.DWORD), ("rcBar", wintypes.RECT),
                        ("hMenu", wintypes.HMENU), ("hwndMenu", wintypes.HWND),
                        ("fBarFocused", wintypes.BOOL),
                        ("fFocused", wintypes.BOOL))

        with tempfile.TemporaryDirectory(prefix="mydm-theme-live-") as folder:
            environment = os.environ.copy()
            for name in ("LOCALAPPDATA", "APPDATA", "USERPROFILE"):
                path = pathlib.Path(folder) / name
                path.mkdir()
                environment[name] = str(path)
            process = subprocess.Popen((executable, "--ui-dialog-test"),
                                       env=environment)
            try:
                def find_owned_window(class_name):
                    current = None
                    while True:
                        current = user.FindWindowExW(None, current, class_name,
                                                     None)
                        if not current:
                            return None
                        pid = wintypes.DWORD()
                        user.GetWindowThreadProcessId(current,
                                                      ctypes.byref(pid))
                        if pid.value == process.pid:
                            return current

                deadline = time.monotonic() + 10
                window = None
                while time.monotonic() < deadline:
                    window = find_owned_window("MyDMNativePreview")
                    if window:
                        break
                    time.sleep(.05)
                self.assertTrue(window, f"separate preview did not open; "
                                f"process exit={process.poll()}")

                def colors():
                    info = MenuBarInfo()
                    info.cbSize = ctypes.sizeof(info)
                    if not user.GetMenuBarInfo(window, -3, 0,
                                               ctypes.byref(info)):
                        return None  # HWND exists before WM_CREATE finishes.
                    user.RedrawWindow(window, None, None, 0x185)
                    rect = wintypes.RECT()
                    self.assertTrue(user.GetWindowRect(window,
                                                       ctypes.byref(rect)))
                    dc = user.GetWindowDC(window)
                    self.assertTrue(dc)
                    try:
                        trailing = gdi.GetPixel(
                            dc, rect.right - rect.left - 35,
                            info.rcBar.top - rect.top + 8)
                    finally:
                        user.ReleaseDC(window, dc)
                    dc = user.GetDC(window)
                    self.assertTrue(dc)
                    try:
                        # Python packs the first tile at x=1, pady=3, so
                        # sample the band's top margin, not the button.
                        toolbar = gdi.GetPixel(dc, 2, 1)
                    finally:
                        user.ReleaseDC(window, dc)
                    return trailing, toolbar

                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and colors() != (
                        0x1d1d1d, 0x1d1d1d):
                    time.sleep(.05)
                self.assertEqual(colors(), (0x1d1d1d, 0x1d1d1d))
                add_button = user.GetDlgItem(window, 102)
                self.assertTrue(add_button, "Add URL toolbar button missing")

                def add_button_color():
                    dc = user.GetDC(add_button)
                    self.assertTrue(dc)
                    try:
                        return gdi.GetPixel(dc, 2, 2)
                    finally:
                        user.ReleaseDC(add_button, dc)

                self.assertEqual(add_button_color(), 0x1d1d1d)
                tree = user.GetDlgItem(window, 106)
                self.assertTrue(tree, "category tree missing")
                self.assertTrue(user.GetWindowLongPtrW(tree, -16) & 0x1000,
                                "tree should select the full row")

                def border_and_selection():
                    result = []
                    # The Find edit (130) is hidden in normal mode (Python
                    # has no permanent find box); sample visible frames.
                    for control in (tree, user.GetDlgItem(window, 103),
                                    user.GetDlgItem(window, 107)):
                        self.assertTrue(control)
                        dc = user.GetWindowDC(control)
                        self.assertTrue(dc)
                        try:
                            result.append((gdi.GetPixel(dc, 0, 0),
                                           gdi.GetPixel(dc, 1, 1)))
                        finally:
                            user.ReleaseDC(control, dc)
                    dc = user.GetDC(tree)
                    self.assertTrue(dc)
                    try:
                        result.append(gdi.GetPixel(dc, 145, 9))
                    finally:
                        user.ReleaseDC(tree, dc)
                    return result

                # Details is hidden by default (Python parity); show it via
                # View > Details before sampling its flat border.
                user.PostMessageW(window, 0x0111, 270, 0)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and border_and_selection() != (
                        [(0x454545, 0x252525)] * 3 + [0xb56f2f]):
                    time.sleep(.05)
                self.assertEqual(border_and_selection(),
                                 [(0x454545, 0x252525)] * 3 + [0xb56f2f])

                gdi.CreateCompatibleDC.argtypes = (wintypes.HDC,)
                gdi.CreateCompatibleDC.restype = wintypes.HDC
                gdi.CreateCompatibleBitmap.argtypes = (
                    wintypes.HDC, ctypes.c_int, ctypes.c_int)
                gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
                gdi.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
                gdi.SelectObject.restype = wintypes.HGDIOBJ
                gdi.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
                gdi.DeleteDC.argtypes = (wintypes.HDC,)
                user.PrintWindow.argtypes = (
                    wintypes.HWND, wintypes.HDC, wintypes.UINT)
                user.PrintWindow.restype = wintypes.BOOL

                def header_colors():
                    # The preview is PerMonitorV2-aware while this test
                    # process is not, so cross-process rects/pixels are
                    # virtualized at >100% system scaling. PrintWindow
                    # into an oversized bitmap renders at physical size;
                    # scan for the header's content bottom (edge row).
                    lst = user.GetDlgItem(window, 103)
                    hdr = user.SendMessageW(lst, 0x101F, 0, 0)
                    self.assertTrue(hdr)
                    screen = user.GetDC(None)
                    self.assertTrue(screen)
                    memory = gdi.CreateCompatibleDC(screen)
                    bitmap = gdi.CreateCompatibleBitmap(screen, 1400, 90)
                    previous = gdi.SelectObject(memory, bitmap)
                    try:
                        if not user.PrintWindow(hdr, memory, 1):
                            return None
                        edge_y = max(
                            y for y in range(40)
                            if gdi.GetPixel(memory, 10, y) != 0)
                        return (gdi.GetPixel(memory, 10, 2),
                                gdi.GetPixel(memory, 400, 2),
                                gdi.GetPixel(memory, 10, edge_y))
                    finally:
                        gdi.SelectObject(memory, previous)
                        gdi.DeleteObject(bitmap)
                        gdi.DeleteDC(memory)
                        user.ReleaseDC(None, screen)

                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and header_colors() != (
                        0x303030, 0x303030, 0x454545):
                    time.sleep(.05)
                self.assertEqual(header_colors(), (0x303030, 0x303030, 0x454545))
                user.PostMessageW(window, 0x0111, 102, 0)  # Add URL dialog
                deadline = time.monotonic() + 5
                dialog = None
                while time.monotonic() < deadline:
                    dialog = find_owned_window("MyDMNativeAddLink")
                    if dialog:
                        break
                    time.sleep(.05)
                self.assertTrue(dialog, "Add URL dialog did not open")
                button = user.GetDlgItem(dialog, 605)
                self.assertTrue(button, "Add button missing")

                def dialog_colors():
                    result = []
                    for control in (dialog, button):
                        dc = user.GetDC(control)
                        self.assertTrue(dc)
                        try:
                            result.append(gdi.GetPixel(dc, 4, 4))
                        finally:
                            user.ReleaseDC(control, dc)
                    return tuple(result)

                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and dialog_colors() != (
                        0x222222, 0xd69a4a):
                    time.sleep(.05)
                # Add is the default (accent-blue) button, as in Python.
                self.assertEqual(dialog_colors(), (0x222222, 0xd69a4a))
                user.PostMessageW(window, 0x0111, 138, 0)  # Light mode
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and (
                        user.GetPropW(window, "MyDMThemeDark") != 1 or
                        colors() != (0xefefef, 0xefefef) or
                        dialog_colors() != (0xf8f8f8, 0xb87423)):
                    time.sleep(.05)
                self.assertEqual(colors(), (0xefefef, 0xefefef))
                self.assertEqual(add_button_color(), 0xefefef)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and border_and_selection() != (
                        [(0xcfcfcf, 0xffffff)] * 3 + [0xc7742b]):
                    time.sleep(.05)
                self.assertEqual(border_and_selection(),
                                 [(0xcfcfcf, 0xffffff)] * 3 + [0xc7742b])
                self.assertEqual(header_colors(), (0xe4e4e4, 0xe4e4e4, 0xcfcfcf))
                self.assertEqual(dialog_colors(), (0xf8f8f8, 0xb87423))
                # Close Add URL first so it cannot occlude the sampled
                # Options tab pixel when the two windows overlap.
                user.PostMessageW(dialog, 0x0111, 609, 0)  # Cancel
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and user.IsWindow(dialog):
                    time.sleep(.05)
                self.assertFalse(user.IsWindow(dialog),
                                 f"Add URL did not close; exit={process.poll()}")
                user.PostMessageW(window, 0x0111, 217, 0)  # Options
                deadline = time.monotonic() + 5
                options = None
                while time.monotonic() < deadline:
                    options = find_owned_window("MyDMNativeOptionsDialog")
                    if options:
                        break
                    time.sleep(.05)
                self.assertTrue(options, "Options dialog did not open")
                tab = None
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    tab = user.FindWindowExW(options, None, "SysTabControl32",
                                             None)
                    if tab:
                        break
                    time.sleep(.05)
                self.assertTrue(tab, "Options tabs missing")

                gdi.CreateCompatibleDC.argtypes = (wintypes.HDC,)
                gdi.CreateCompatibleDC.restype = wintypes.HDC
                gdi.CreateCompatibleBitmap.argtypes = (
                    wintypes.HDC, ctypes.c_int, ctypes.c_int)
                gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
                gdi.SelectObject.argtypes = (
                    wintypes.HDC, wintypes.HGDIOBJ)
                gdi.SelectObject.restype = wintypes.HGDIOBJ
                gdi.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
                gdi.DeleteDC.argtypes = (wintypes.HDC,)
                user.PrintWindow.argtypes = (
                    wintypes.HWND, wintypes.HDC, wintypes.UINT)
                user.PrintWindow.restype = wintypes.BOOL

                def pane_color():
                    dimensions = wintypes.RECT()
                    if not user.GetClientRect(tab, ctypes.byref(dimensions)):
                        return None
                    if dimensions.right < 80 or dimensions.bottom < 90:
                        return None
                    # Never send TCM_ADJUSTRECT with a pointer from this
                    # *other process*: TCM_* pointers are not marshalled by
                    # Windows. Sample well inside the pane at any size/DPI.
                    # PrintWindow renders the tab itself, so unrelated
                    # windows overlapping it on screen cannot skew samples.
                    screen = user.GetDC(None)
                    if not screen:
                        return None
                    memory = gdi.CreateCompatibleDC(screen)
                    bitmap = gdi.CreateCompatibleBitmap(
                        screen, dimensions.right, dimensions.bottom)
                    previous = gdi.SelectObject(memory, bitmap)
                    try:
                        if not user.PrintWindow(tab, memory, 1):
                            return None
                        width, height = dimensions.right, dimensions.bottom
                        points = [(width // 8, height // 2),
                                  (width // 8, height * 3 // 4),
                                  (width * 7 // 8, height // 2),
                                  (width * 7 // 8, height * 3 // 4),
                                  (width // 2, height * 3 // 4)]
                        samples = [gdi.GetPixel(memory, x, y)
                                   for x, y in points]
                        return collections.Counter(samples).most_common(1)[0][0]
                    finally:
                        gdi.SelectObject(memory, previous)
                        gdi.DeleteObject(bitmap)
                        gdi.DeleteDC(memory)
                        user.ReleaseDC(None, screen)

                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and pane_color() != 0xf8f8f8:
                    time.sleep(.05)
                debug_rect = wintypes.RECT()
                user.GetClientRect(tab, ctypes.byref(debug_rect))
                self.assertEqual(pane_color(), 0xf8f8f8,
                                 f"options={user.IsWindow(options)} "
                                 f"tab={user.IsWindow(tab)} "
                                 f"rect={debug_rect.right}x{debug_rect.bottom} "
                                 f"exit={process.poll()}")
                user.PostMessageW(window, 0x0111, 138, 0)  # Dark mode
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and (
                        user.GetPropW(window, "MyDMThemeDark") != 2 or
                        colors() != (0x1d1d1d, 0x1d1d1d) or
                        pane_color() != 0x222222):
                    time.sleep(.05)
                self.assertEqual(colors(), (0x1d1d1d, 0x1d1d1d))
                self.assertEqual(pane_color(), 0x222222)
                user.PostMessageW(options, 0x0111, 5030, 0)  # Cancel
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and user.IsWindow(options):
                    time.sleep(.05)
                self.assertFalse(user.IsWindow(options),
                                 f"Options did not close; exit={process.poll()}")
                user.PostMessageW(window, 0x0111, 132, 0)  # Exit
                self.assertEqual(process.wait(timeout=12), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
