"""Read real Windows file-association icons for Tk, using only the standard library."""

from __future__ import annotations

import ctypes
import os
import io
import struct
import sys
import zlib
from ctypes import wintypes


def _packaged_icon_png(extension: str, size: int) -> bytes | None:
    """Resolve indirect MSIX/UWP file-association icons (e.g. Media Player).

    SHGetFileInfoW returns the generic blank-page icon for these associations
    even though Explorer displays the application's PNG resource.
    """
    try:
        query = ctypes.windll.shlwapi.AssocQueryStringW
        query.argtypes = [wintypes.DWORD, ctypes.c_int, wintypes.LPCWSTR,
                          wintypes.LPCWSTR, wintypes.LPWSTR,
                          ctypes.POINTER(wintypes.DWORD)]
        length = wintypes.DWORD(2048)
        location = ctypes.create_unicode_buffer(length.value)
        if query(0, 15, extension, None, location, ctypes.byref(length)):
            return None
        if not location.value.startswith("@{"):
            return None
        load = ctypes.windll.shlwapi.SHLoadIndirectString
        load.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.UINT,
                         ctypes.c_void_p]
        resolved = ctypes.create_unicode_buffer(2048)
        if load(location.value, resolved, len(resolved), None):
            return None
        if not resolved.value.lower().endswith(".png"):
            return None
        from PIL import Image  # bundled for toolbar art; lazy for non-Windows
        with Image.open(resolved.value) as source:
            image = source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="PNG")
            return output.getvalue()
    except (AttributeError, OSError, ImportError, ValueError):
        return None


def show_open_with(path: str, owner: int = 0) -> None:
    """Show the Windows Open With picker and execute the chosen application."""
    if sys.platform != "win32":
        raise OSError("Open With is only available on Windows")

    class OpenAsInfo(ctypes.Structure):
        _fields_ = [("pcszFile", wintypes.LPCWSTR),
                    ("pcszClass", wintypes.LPCWSTR), ("oaifInFlags", wintypes.DWORD)]

    info = OpenAsInfo(os.path.abspath(path), None, 0x0001 | 0x0004)
    dialog = ctypes.windll.shell32.SHOpenWithDialog
    dialog.argtypes = [wintypes.HWND, ctypes.POINTER(OpenAsInfo)]
    dialog.restype = ctypes.c_long  # HRESULT
    result = dialog(owner, ctypes.byref(info))
    if result < 0 and result != -2147023673:  # user canceled: HRESULT_FROM_WIN32(ERROR_CANCELLED)
        raise OSError(f"Windows Open With failed (HRESULT 0x{result & 0xffffffff:08x})")


class _ShellFileInfo(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON), ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", ctypes.c_wchar * 260),
        ("szTypeName", ctypes.c_wchar * 80),
    ]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [("bmiHeader", _BitmapInfoHeader),
                ("bmiColors", wintypes.DWORD * 3)]


def _chunk(tag: bytes, body: bytes) -> bytes:
    return (struct.pack(">I", len(body)) + tag + body +
            struct.pack(">I", zlib.crc32(tag + body) & 0xffffffff))


def _png_from_bgra(raw: bytes, size: int) -> bytes:
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter: none
        for x in range(size):
            pos = 4 * (y * size + x)
            blue, green, red, alpha = raw[pos:pos + 4]
            # Windows 32-bit icons are typically premultiplied.
            if 0 < alpha < 255:
                red, green, blue = (
                    min(255, channel * 255 // alpha)
                    for channel in (red, green, blue)
                )
            rows.extend((red, green, blue, alpha))
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) +
            _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b""))


def associated_icon_png(filename: str, *, size: int = 20) -> bytes | None:
    """Return the Shell's icon for an existing file or a file extension.

    No files are created and the icon handles/bitmap are released on every call.
    Returns None when Windows or the association is unavailable.
    """
    if sys.platform != "win32" or size < 1 or size > 128:
        return None
    extension = os.path.splitext(filename)[1].lower()
    if extension:
        packaged = _packaged_icon_png(extension, size)
        if packaged:
            return packaged
    path = os.path.abspath(filename) if os.path.isfile(filename) else ""
    query = path or (os.path.splitext(filename)[1] or "file")
    flags = 0x100 | (0 if path else 0x10)  # ICON | USEFILEATTRIBUTES
    info = _ShellFileInfo()
    icon = None
    dc = bitmap = old = None
    try:
        shell = ctypes.windll.shell32.SHGetFileInfoW
        shell.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                          ctypes.POINTER(_ShellFileInfo), wintypes.UINT, wintypes.UINT]
        shell.restype = ctypes.c_size_t
        if not shell(query, 0x80, ctypes.byref(info), ctypes.sizeof(info), flags):
            return None
        icon = info.hIcon
        if not icon:
            return None
        gdi, user = ctypes.windll.gdi32, ctypes.windll.user32
        user.DestroyIcon.argtypes = [wintypes.HICON]
        gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi.CreateCompatibleDC.restype = wintypes.HDC
        gdi.CreateDIBSection.argtypes = [
            wintypes.HDC, ctypes.POINTER(_BitmapInfo), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        ]
        gdi.CreateDIBSection.restype = wintypes.HBITMAP
        gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi.SelectObject.restype = wintypes.HGDIOBJ
        gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi.DeleteDC.argtypes = [wintypes.HDC]
        user.DrawIconEx.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.HICON,
            ctypes.c_int, ctypes.c_int, wintypes.UINT, wintypes.HBRUSH, wintypes.UINT,
        ]
        user.DrawIconEx.restype = wintypes.BOOL
        image = _BitmapInfo()
        image.bmiHeader.biSize = ctypes.sizeof(_BitmapInfoHeader)
        image.bmiHeader.biWidth = size
        image.bmiHeader.biHeight = -size  # top-down, matches PNG row order
        image.bmiHeader.biPlanes = 1
        image.bmiHeader.biBitCount = 32
        dc = gdi.CreateCompatibleDC(None)
        if not dc:
            return None
        pixels = ctypes.c_void_p()
        bitmap = gdi.CreateDIBSection(dc, ctypes.byref(image), 0,
                                      ctypes.byref(pixels), None, 0)
        if not bitmap or not pixels:
            return None
        old = gdi.SelectObject(dc, bitmap)
        if not user.DrawIconEx(dc, 0, 0, icon, size, size, 0, None, 3):
            return None
        return _png_from_bgra(ctypes.string_at(pixels, size * size * 4), size)
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    finally:
        if dc:
            if old:
                gdi.SelectObject(dc, old)
            if bitmap:
                gdi.DeleteObject(bitmap)
            gdi.DeleteDC(dc)
        if icon:
            ctypes.windll.user32.DestroyIcon(icon)
