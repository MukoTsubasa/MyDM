"""Windows UI font settings, with a Tk-compatible fallback."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes


class _LogFont(ctypes.Structure):
    _fields_ = [
        ("height", wintypes.LONG), ("width", wintypes.LONG),
        ("escapement", wintypes.LONG), ("orientation", wintypes.LONG),
        ("weight", wintypes.LONG), ("italic", wintypes.BYTE),
        ("underline", wintypes.BYTE), ("strikeout", wintypes.BYTE),
        ("charset", wintypes.BYTE), ("out_precision", wintypes.BYTE),
        ("clip_precision", wintypes.BYTE), ("quality", wintypes.BYTE),
        ("pitch_and_family", wintypes.BYTE), ("face", wintypes.WCHAR * 32),
    ]


class _NonClientMetrics(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.UINT), ("border", ctypes.c_int),
        ("scroll_width", ctypes.c_int), ("scroll_height", ctypes.c_int),
        ("caption_width", ctypes.c_int), ("caption_height", ctypes.c_int),
        ("caption_font", _LogFont),
        ("small_caption_width", ctypes.c_int), ("small_caption_height", ctypes.c_int),
        ("small_caption_font", _LogFont),
        ("menu_width", ctypes.c_int), ("menu_height", ctypes.c_int),
        ("menu_font", _LogFont), ("status_font", _LogFont),
        ("message_font", _LogFont), ("padded_border_width", ctypes.c_int),
    ]


def system_ui_font() -> tuple[str, int] | None:
    """Return the active Windows message font in points (not hardcoded Segoe UI).

    Windows reports the LOGFONT height in pixels at the system DPI; Tk handles
    converting point sizes to pixels at the current monitor DPI.
    """
    if sys.platform != "win32":
        return None
    try:
        metrics = _NonClientMetrics()
        metrics.size = ctypes.sizeof(metrics)
        spi = ctypes.windll.user32.SystemParametersInfoW
        spi.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        spi.restype = wintypes.BOOL
        if not spi(0x29, metrics.size, ctypes.byref(metrics), 0):
            return None
        dpi = ctypes.windll.user32.GetDpiForSystem()
        height = metrics.message_font.height
        if not (dpi and height < 0 and metrics.message_font.face):
            return None
        return metrics.message_font.face, max(6, round(-height * 72 / dpi))
    except (AttributeError, OSError, ValueError):
        return None
