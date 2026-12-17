"""Windows notification-area icon with a native Restore / Exit menu.

Win32 messages run on a dedicated thread. Tk is touched only by the GUI's
refresh timer, which drains ``events`` on the Tk thread.
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
from ctypes import wintypes


class TrayIcon:
    def __init__(self):
        self.events: queue.Queue[str] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._hwnd = 0
        self._ready = threading.Event()

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        self._thread = threading.Thread(target=self._run, daemon=True, name="MyDM tray")
        self._thread.start()
        self._ready.wait(3)
        return bool(self._hwnd)

    def stop(self) -> None:
        if self._hwnd:
            ctypes.windll.user32.PostMessageW(self._hwnd, 0x0010, 0, 0)  # WM_CLOSE
        if self._thread and threading.current_thread() is not self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        user = ctypes.windll.user32
        shell = ctypes.windll.shell32
        kernel = ctypes.windll.kernel32
        HINSTANCE = wintypes.HINSTANCE
        LRESULT = wintypes.LPARAM
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", HINSTANCE), ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

        class NOTIFYICONDATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                        ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                        ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                        ("szTip", ctypes.c_wchar * 128), ("dwState", wintypes.DWORD),
                        ("dwStateMask", wintypes.DWORD), ("szInfo", ctypes.c_wchar * 256),
                        ("uTimeoutOrVersion", wintypes.UINT), ("szInfoTitle", ctypes.c_wchar * 64),
                        ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16),
                        ("hBalloonIcon", wintypes.HICON)]

        kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel.GetModuleHandleW.restype = HINSTANCE
        user.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
        user.RegisterClassW.restype = wintypes.ATOM
        user.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, HINSTANCE, ctypes.c_void_p]
        user.CreateWindowExW.restype = wintypes.HWND
        user.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, wintypes.LPARAM]
        user.DefWindowProcW.restype = LRESULT
        user.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
        user.LoadIconW.restype = wintypes.HICON
        shell.ExtractIconExW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON),
            ctypes.c_void_p, wintypes.UINT]
        shell.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATA)]
        user.CreatePopupMenu.restype = wintypes.HMENU
        user.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                     ctypes.c_size_t, wintypes.LPCWSTR]
        user.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
        user.DestroyMenu.argtypes = [wintypes.HMENU]
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
        user.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                     wintypes.UINT, wintypes.UINT]
        user.SetForegroundWindow.argtypes = [wintypes.HWND]
        user.DestroyWindow.argtypes = [wintypes.HWND]
        user.UnregisterClassW.argtypes = [wintypes.LPCWSTR, HINSTANCE]
        WM_TRAY = 0x8001
        WM_COMMAND, WM_DESTROY = 0x0111, 0x0002
        WM_RBUTTONUP, WM_CONTEXTMENU, WM_LBUTTONDBLCLK = 0x0205, 0x007B, 0x0203
        NIM_ADD, NIM_DELETE, NIF_MESSAGE, NIF_ICON, NIF_TIP = 0, 2, 1, 2, 4
        module = kernel.GetModuleHandleW(None)
        class_name = f"MyDMTray{os.getpid()}"
        icon = wintypes.HICON()
        extracted = (wintypes.HICON * 1)()
        try:
            shell.ExtractIconExW(sys.executable, 0, extracted, None, 1)
            icon = extracted[0]
        except (AttributeError, OSError):
            pass
        if not icon:
            icon = user.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION

        def menu(hwnd):
            popup = user.CreatePopupMenu()
            if not popup:
                return
            try:
                user.AppendMenuW(popup, 0, 1, "Restore")
                user.AppendMenuW(popup, 0x800, 0, None)  # MF_SEPARATOR
                user.AppendMenuW(popup, 0, 2, "Exit")
                point = wintypes.POINT()
                user.GetCursorPos(ctypes.byref(point))
                user.SetForegroundWindow(hwnd)
                command = user.TrackPopupMenu(popup, 0x100 | 0x0002,
                                              point.x, point.y, 0, hwnd, None)
                if command == 1:
                    self.events.put("restore")
                elif command == 2:
                    self.events.put("exit")
                user.PostMessageW(hwnd, 0, 0, 0)
            finally:
                user.DestroyMenu(popup)

        def callback(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                if lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    menu(hwnd)
                elif lparam == WM_LBUTTONDBLCLK:
                    self.events.put("restore")
                return 0
            if msg == WM_COMMAND:
                return 0
            if msg == WM_DESTROY:
                shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
                self._hwnd = 0
                user.PostQuitMessage(0)
                return 0
            return user.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._callback = WNDPROC(callback)  # hold the callback for the window lifetime
        data = NOTIFYICONDATA()
        registration = WNDCLASS()
        registration.lpfnWndProc = self._callback
        registration.hInstance = module
        registration.lpszClassName = class_name
        try:
            if not user.RegisterClassW(ctypes.byref(registration)):
                return
            hwnd = user.CreateWindowExW(0, class_name, "MyDM tray", 0,
                                        0, 0, 0, 0, None, None, module, None)
            if not hwnd:
                return
            data.cbSize = ctypes.sizeof(data)
            data.hWnd = hwnd
            data.uID = 1
            data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            data.uCallbackMessage = WM_TRAY
            data.hIcon = icon
            data.szTip = "MyDM Beta"
            if not shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
                user.DestroyWindow(hwnd)
                return
            self._hwnd = hwnd
            self._ready.set()
            message = wintypes.MSG()
            while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user.TranslateMessage(ctypes.byref(message))
                user.DispatchMessageW(ctypes.byref(message))
        finally:
            self._ready.set()
            if extracted[0]:
                user.DestroyIcon(extracted[0])
            user.UnregisterClassW(class_name, module)
