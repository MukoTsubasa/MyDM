"""Native window helpers shared by the main window and dialogs."""

from __future__ import annotations

import sys
import tkinter as tk

from app import theme


def enable_dpi_awareness() -> None:
    """Stop Windows from bitmap-scaling Tk windows on high-DPI monitors."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def setup_window(window: tk.Misc, width: int, height: int, *,
                 title: str | None = None, resizable: bool = False) -> float:
    """Size and center a standalone dialog for its monitor, then activate it."""
    enable_dpi_awareness()
    if title is not None:
        window.title(title)
    dpi = monitor_dpi(window)
    scale = dpi / 96
    window.tk.call("tk", "scaling", dpi / 72)
    left, top, right, bottom = monitor_work_area(window)
    pixel_width = max(1, min(round(width * scale), right - left))
    pixel_height = max(1, min(round(height * scale), bottom - top))
    window.geometry(
        f"{pixel_width}x{pixel_height}+{left + (right - left - pixel_width) // 2}"
        f"+{top + (bottom - top - pixel_height) // 2}")
    window.resizable(resizable, resizable)
    window.deiconify()
    window.lift()
    window.focus_force()
    dark_titlebar(window)
    return scale


def _window_hwnd(window: tk.Misc) -> int:
    """Return the outer Windows frame, not Tk's client-area child handle."""
    try:
        return int(window.wm_frame(), 0)
    except (ValueError, tk.TclError):
        import ctypes
        from ctypes import wintypes
        ancestor = ctypes.windll.user32.GetAncestor
        ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
        ancestor.restype = wintypes.HWND
        return ancestor(window.winfo_id(), 2)


def _apply_titlebar(window: tk.Misc, *, force: bool = False) -> None:
    if sys.platform != "win32" or not window.winfo_exists():
        return
    mode = theme.ACTIVE_MODE
    if not force and getattr(window, "_titlebar_mode", None) == mode:
        return
    try:
        import ctypes
        enabled = ctypes.c_int(0 if mode == "light" else 1)
        hwnd = ctypes.c_void_p(_window_hwnd(window))
        applied = False
        for attribute in (20, 19):  # Windows 10/11 immersive dark mode
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(enabled), ctypes.sizeof(enabled)) == 0:
                applied = True
        if applied:
            palette = theme.THEMES[mode]
            for attribute, key in ((35, "HEADER_BG"), (36, "FG")):
                color = palette[key].lstrip("#")
                red, green, blue = bytes.fromhex(color)
                value = ctypes.c_uint(red | (green << 8) | (blue << 16))
                # Explicit caption colors are available on Windows 11; on
                # Windows 10 the immersive-dark attribute remains the fallback.
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
            # Setting the DWM attributes updates the caption immediately. A
            # SetWindowPos/SWP_FRAMECHANGED hack would force a non-client
            # repaint, which is what made the caption flash white or black.
            window._titlebar_mode = mode
    except (AttributeError, OSError, ValueError, tk.TclError):
        pass


def refresh_titlebar(window: tk.Misc) -> None:
    """Reapply DWM colors and repaint the non-client frame after activation."""
    if sys.platform != "win32":
        return
    try:
        if not window.winfo_exists() or not window.winfo_viewable():
            return
        _apply_titlebar(window, force=True)
        import ctypes
        redraw = ctypes.windll.user32.RedrawWindow
        redraw.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                           ctypes.c_void_p, ctypes.c_uint]
        redraw.restype = ctypes.c_int
        # RDW_INVALIDATE | RDW_UPDATENOW | RDW_FRAME: include the
        # non-client area without changing frame geometry.
        redraw(ctypes.c_void_p(_window_hwnd(window)), None, None,
               0x0001 | 0x0100 | 0x0400)
    except (AttributeError, OSError, ValueError, tk.TclError):
        pass


def sync_titlebars(windows) -> None:
    """Reapply the active title-bar mode if Windows reset any window."""
    if sys.platform != "win32":
        return
    desired = 0 if theme.ACTIVE_MODE == "light" else 1
    for window in windows:
        try:
            import ctypes
            hwnd = ctypes.c_void_p(_window_hwnd(window))
            current = ctypes.c_int(-1)
            result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                hwnd, 20, ctypes.byref(current), ctypes.sizeof(current))
            if result == 0 and current.value != desired:
                window._titlebar_mode = None
                _apply_titlebar(window, force=True)
        except (AttributeError, OSError, ValueError, tk.TclError):
            pass


def dark_titlebar(window: tk.Misc) -> None:
    """Apply the palette now and again when Windows first maps the frame."""
    if sys.platform != "win32":
        return
    if not getattr(window, "_titlebar_map_bound", False):
        window._titlebar_map_bound = True

        def refresh_frame(event):
            if event.widget is window:
                window.after_idle(lambda: _apply_titlebar(window, force=True)
                                  if window.winfo_exists() else None)

        window.bind("<Map>", refresh_frame, add="+")
        window.bind("<FocusIn>", refresh_frame, add="+")
        window.bind("<FocusOut>", refresh_frame, add="+")
    _apply_titlebar(window)


def _monitor_handle(master: tk.Misc | None = None):
    """Nearest monitor for a visible parent, otherwise the pointer."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    if master is not None and master.winfo_viewable():
        function = user32.MonitorFromWindow
        function.argtypes = [wintypes.HWND, wintypes.DWORD]
        function.restype = wintypes.HANDLE
        return function(_window_hwnd(master), 2)

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    pointer = POINT()
    user32.GetCursorPos(ctypes.byref(pointer))
    function = user32.MonitorFromPoint
    function.argtypes = [POINT, wintypes.DWORD]
    function.restype = wintypes.HANDLE
    return function(pointer, 2)


def monitor_dpi(window: tk.Misc, master: tk.Misc | None = None) -> int:
    """DPI of the monitor where a new window will appear."""
    if sys.platform == "win32":
        try:
            import ctypes
            dpi_x, dpi_y = ctypes.c_uint(), ctypes.c_uint()
            function = ctypes.windll.shcore.GetDpiForMonitor
            function.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                 ctypes.POINTER(ctypes.c_uint),
                                 ctypes.POINTER(ctypes.c_uint)]
            if function(_monitor_handle(master), 0,
                        ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0 and dpi_x.value:
                return dpi_x.value
        except (AttributeError, OSError, ValueError, tk.TclError):
            pass
    return round(float(window.tk.call("tk", "scaling")) * 72)


def monitor_work_area(window: tk.Misc, master: tk.Misc | None = None
                      ) -> tuple[int, int, int, int]:
    """Physical-pixel work area of the parent monitor (or pointer monitor)."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class RECT(ctypes.Structure):
                _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                            ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                            ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]

            user32 = ctypes.windll.user32
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(info)
            get_info = user32.GetMonitorInfoW
            get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
            if get_info(_monitor_handle(master), ctypes.byref(info)):
                area = info.rcWork
                return area.left, area.top, area.right, area.bottom
        except (AttributeError, OSError, ValueError, tk.TclError):
            pass
    left, top = window.winfo_vrootx(), window.winfo_vrooty()
    return (left, top, left + window.winfo_screenwidth(),
            top + window.winfo_screenheight())


def _clamp(value: int, start: int, end: int, length: int) -> int:
    return max(start, min(value, max(start, end - length)))


def center_dialog(dialog: tk.Toplevel, master: tk.Misc, *,
                  activate: bool = True) -> None:
    """Place a dialog over its parent, constrained to the screen.

    ``activate=False`` is for browser-initiated dialogs that must not raise the
    main window; those surface and focus themselves via ``show_capture_dialog``.
    """
    # Geometry calculation creates/maps the native frame on Windows. Keep it
    # hidden until sizing, placement and title-bar styling are complete.
    dialog.withdraw()
    dialog.update_idletasks()
    width = max(dialog.winfo_width(), dialog.winfo_reqwidth())
    height = max(dialog.winfo_height(), dialog.winfo_reqheight())
    left, top, right, bottom = monitor_work_area(dialog, master)
    visible = master.state() == "normal" and master.winfo_viewable()
    if visible:
        target_x = master.winfo_rootx() + master.winfo_width() // 2
        target_y = master.winfo_rooty() + master.winfo_height() // 2
    else:
        target_x, target_y = (left + right) // 2, (top + bottom) // 2
    # Tk's geometry() origin is the client area, while the work area and the
    # master's root coordinates include the native frame. Use the *master's*
    # offsets (it is already mapped, so they are always valid) instead of the
    # dialog's root position, which is 0 until the first map and caused popup
    # windows to drift down and right.
    try:
        frame_dx = master.winfo_rootx() - master.winfo_x()
        frame_dy = master.winfo_rooty() - master.winfo_y()
    except (tk.TclError, TypeError):
        frame_dx = frame_dy = 0
    x = _clamp(target_x - width // 2 - frame_dx, left, right, width)
    y = _clamp(target_y - height // 2 - frame_dy, top, bottom, height)
    dialog.geometry(f"{width}x{height}+{x}+{y}")
    dark_titlebar(dialog)
    dialog.deiconify()
    if activate:
        # Dialogs shown from an idle callback (Options, Grabber, ...) are mapped
        # without Windows activating them, so their title bar stays inactive
        # and they appear behind the main window. Raise and focus those popups.
        dialog.lift()
        dialog.focus_force()


def fit_window_to_content(window: tk.Misc, *, margin_x: int = 8,
                          margin_y: int = 8) -> None:
    """Size a window to its requested content and re-center it on its monitor.

    Standalone tools such as the installer build their widgets first, then call
    this instead of relying on a guessed fixed geometry, which otherwise leaves
    large empty bands around the content.
    """
    window.update_idletasks()
    width = max(1, window.winfo_reqwidth() + margin_x * 2)
    height = max(1, window.winfo_reqheight() + margin_y * 2)
    left, top, right, bottom = monitor_work_area(window)
    width = min(width, right - left)
    height = min(height, bottom - top)
    x = left + (right - left - width) // 2
    y = top + (bottom - top - height) // 2
    window.geometry(f"{width}x{height}+{x}+{y}")


def show_capture_dialog(dialog: tk.Toplevel) -> None:
    """Surface a browser-initiated dialog above other applications."""
    dialog.deiconify()
    dialog.attributes("-topmost", True)
    dialog.lift()
    dialog.focus_force()
