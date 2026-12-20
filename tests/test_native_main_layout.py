"""Main-window geometry bands, sidebar topology and Find behavior.

These are live Win32 checks against the native preview executable. They
assert the *non-theme* layout relationships and the Python-derived sidebar
model; they are not a screenshot/pixel parity sign-off.

Set MYDM_NATIVE_TEST_EXE to the preview under test (the same variable
tests/test_native.py uses).
"""

import ctypes
import json
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from ctypes import wintypes


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   (pathlib.Path(__file__).resolve().parents[1] /
                    "native" / "out" / "MyDMNative.exe"))

# Win32 messages / notifications used below.
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
TVM_GETNEXTITEM = 0x110A
TVM_GETITEMW = 0x113E
TVM_SELECTITEM = 0x110B
LVM_GETITEMCOUNT = 0x1004
LVM_GETNEXTITEM = 0x100C
TVGN_ROOT, TVGN_PARENT, TVGN_NEXTVISIBLE, TVGN_CARET = 0, 3, 6, 9
LVNI_SELECTED = 0x0002

ID_FIND, ID_FIND_NEXT = 119, 220
ID_TOGGLE_CATEGORIES, ID_DETAILS_TOGGLE = 269, 270


class TVITEMW(ctypes.Structure):
    _fields_ = [
        ("mask", wintypes.UINT), ("hItem", wintypes.HANDLE),
        ("state", wintypes.UINT), ("stateMask", wintypes.UINT),
        ("pszText", wintypes.LPWSTR), ("cchTextMax", ctypes.c_int),
        ("iImage", ctypes.c_int), ("iSelectedImage", ctypes.c_int),
        ("cChildren", ctypes.c_int), ("lParam", wintypes.LPARAM)]


class LVCOLUMNW(ctypes.Structure):
    _fields_ = [
        ("mask", wintypes.UINT), ("fmt", ctypes.c_int), ("cx", ctypes.c_int),
        ("pszText", wintypes.LPWSTR), ("cchTextMax", ctypes.c_int),
        ("iSubItem", ctypes.c_int), ("iImage", ctypes.c_int),
        ("iOrder", ctypes.c_int)]


class LVITEMW(ctypes.Structure):
    _fields_ = [
        ("mask", wintypes.UINT), ("iItem", ctypes.c_int),
        ("iSubItem", ctypes.c_int), ("state", wintypes.UINT),
        ("stateMask", wintypes.UINT), ("pszText", wintypes.LPWSTR),
        ("cchTextMax", ctypes.c_int), ("iImage", ctypes.c_int),
        ("lParam", wintypes.LPARAM), ("iIndent", ctypes.c_int),
        ("iGroupId", ctypes.c_int), ("cColumns", wintypes.UINT),
        ("puColumns", ctypes.c_void_p), ("piColFmt", ctypes.c_void_p),
        ("iGroup", ctypes.c_int)]


# Python download-list model (app/main.py COLUMNS/HEADINGS).
COLUMN_KEYS = ["name", "size", "status", "eta", "rate", "date", "desc"]
COLUMN_HEADINGS = ["File Name", "Size", "Status", "Time left",
                   "Transfer rate", "Last Try Date", "Description"]
DEFAULT_WIDTHS = [210, 65, 60, 60, 75, 80, 180]
ARRANGE_KEYS = ["added", "name", "size", "status", "eta", "rate", "date",
                "desc", "queue", "path", "referer", "parent"]
ID_ARRANGE_FIRST, ID_ARRANGE_DESCENDING = 272, 284
LVM_GETITEMCOUNT = 0x1004
LVM_GETIMAGELIST = 0x1002
LVM_GETITEMW = 0x104B
LVM_GETCOLUMNW = 0x105F
LVM_GETHEADER = 0x101F
HDM_GETITEMCOUNT = 0x1200
HDM_GETORDERARRAY = 0x1211  # HDM_FIRST + 17
LVIF_TEXT, LVIF_IMAGE = 0x0001, 0x0002
LVCF_WIDTH, LVCF_TEXT = 0x0002, 0x0004
LVSIL_SMALL = 1


def expected_px(logical, dpi):
    """MulDiv rounds half away from zero, like native px_at()."""
    return (logical * dpi + 48) // 96


DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


@contextmanager
def scoped_dpi_awareness(context=DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
    """Measure physical pixels: raise this thread to PMv2, restore after.

    GetWindowRect/GetClientRect/ScreenToClient are virtualized for a
    DPI-unaware caller, so at 120+ DPI a preview laid out with px_at()
    would report 96-DPI-scaled rectangles. The previous awareness context
    is restored in a finally block so every other test stays virtualized.
    """
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
    user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    previous = user.SetThreadDpiAwarenessContext(context)
    if not previous:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        user.SetThreadDpiAwarenessContext(previous)


class Win32:
    """Minimal ctypes surface shared by the live-window tests."""

    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        u, k = self.user, self.kernel
        u.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowExW.argtypes = (
            wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
        u.FindWindowExW.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        u.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        u.GetDlgItem.restype = wintypes.HWND
        u.SendMessageW.argtypes = (
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        u.SendMessageW.restype = wintypes.LPARAM
        u.PostMessageW.argtypes = u.SendMessageW.argtypes
        u.IsWindowVisible.argtypes = (wintypes.HWND,)
        u.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        u.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        u.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        u.EnumWindows.argtypes = (
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
            wintypes.LPARAM)
        u.GetDpiForWindow.argtypes = (wintypes.HWND,)
        u.GetDpiForWindow.restype = wintypes.UINT
        k.OpenProcess.argtypes = (
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.OpenProcess.restype = wintypes.HANDLE
        k.VirtualAllocEx.argtypes = (
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
            wintypes.DWORD, wintypes.DWORD)
        k.VirtualAllocEx.restype = ctypes.c_void_p
        k.WriteProcessMemory.argtypes = (
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t))
        k.ReadProcessMemory.argtypes = k.WriteProcessMemory.argtypes
        k.VirtualFreeEx.argtypes = (
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD)
        k.CloseHandle.argtypes = (wintypes.HANDLE,)

    def pid(self, hwnd):
        pid = wintypes.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def class_window_for_pid(self, class_name, process_id):
        """Find this test instance's window, never another running app's."""
        previous = None
        while True:
            previous = self.user.FindWindowExW(
                None, previous, class_name, None)
            if not previous:
                return None
            if self.pid(previous) == process_id:
                return previous

    def rect(self, hwnd, parent=None):
        r = wintypes.RECT()
        self.user.GetWindowRect(hwnd, ctypes.byref(r))
        left, top = r.left, r.top
        if parent:
            point = wintypes.POINT(left, top)
            self.user.ScreenToClient(parent, ctypes.byref(point))
            left, top = point.x, point.y
        return left, top, r.right - r.left, r.bottom - r.top

    def client(self, hwnd):
        r = wintypes.RECT()
        self.user.GetClientRect(hwnd, ctypes.byref(r))
        return r.right, r.bottom

    def visible(self, hwnd):
        return bool(hwnd) and bool(self.user.IsWindowVisible(hwnd))

    def text(self, hwnd, value):
        buffer = ctypes.c_wchar_p(value)
        self.user.SendMessageW(hwnd, WM_SETTEXT, 0,
                               ctypes.cast(buffer, ctypes.c_void_p).value)

    def tree_items(self, process, tree):
        """Visible tree items (handle, depth, label) in display order.

        TVM_GETITEM is a WM_USER message, so the TVITEMW and text buffer
        must live in the target process; the kernel32 read/write calls
        below do that instead of relying on cross-process marshalling.
        """
        k = self.kernel
        access = 0x0008 | 0x0010 | 0x0020  # VM_OPERATION|VM_READ|VM_WRITE
        handle = k.OpenProcess(access, False, process.pid)
        self.assert_process(handle)
        size = ctypes.sizeof(TVITEMW)
        remote = k.VirtualAllocEx(handle, None, size + 1024, 0x3000, 0x04)
        written = ctypes.c_size_t()
        text = ctypes.create_unicode_buffer(512)
        try:
            items = []
            item = self.user.SendMessageW(tree, TVM_GETNEXTITEM, TVGN_ROOT, 0)
            while item:
                depth, parent = 0, item
                while True:
                    parent = self.user.SendMessageW(
                        tree, TVM_GETNEXTITEM, TVGN_PARENT, parent)
                    if not parent:
                        break
                    depth += 1
                info = TVITEMW()
                info.mask = 1  # TVIF_TEXT
                info.hItem = item
                info.pszText = ctypes.cast(remote + size, wintypes.LPWSTR)
                info.cchTextMax = 512
                k.WriteProcessMemory(handle, remote, ctypes.byref(info),
                                     size, ctypes.byref(written))
                self.user.SendMessageW(tree, TVM_GETITEMW, 0, remote)
                k.ReadProcessMemory(handle, remote + size, text, 1024,
                                    ctypes.byref(written))
                items.append((item, depth, text.value))
                item = self.user.SendMessageW(
                    tree, TVM_GETNEXTITEM, TVGN_NEXTVISIBLE, item)
            return items
        finally:
            k.VirtualFreeEx(handle, remote, 0, 0x8000)
            k.CloseHandle(handle)

    def assert_process(self, handle):
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def _remote(self, hwnd):
        k = self.kernel
        access = 0x0008 | 0x0010 | 0x0020  # VM_OPERATION|VM_READ|VM_WRITE
        handle = k.OpenProcess(access, False, self.pid(hwnd))
        self.assert_process(handle)
        return handle

    def _send_struct(self, hwnd, message, wparam, value, text_size=256):
        """Send a struct-with-text message, marshalling through target memory.

        LVM_GETITEM/LVM_GETCOLUMN and HDM_GETITEM are WM_USER messages, so the
        struct and its text buffer must live in the target process.
        """
        k = self.kernel
        handle = self._remote(hwnd)
        size = ctypes.sizeof(value)
        text_bytes = text_size * ctypes.sizeof(ctypes.c_wchar)
        remote = k.VirtualAllocEx(handle, None, size + text_bytes, 0x3000, 0x04)
        written = ctypes.c_size_t()
        text = ctypes.create_unicode_buffer(text_size)
        try:
            value.pszText = ctypes.cast(remote + size, wintypes.LPWSTR)
            value.cchTextMax = text_size
            k.WriteProcessMemory(handle, remote, ctypes.byref(value), size,
                                 ctypes.byref(written))
            result = self.user.SendMessageW(hwnd, message, wparam, remote)
            k.ReadProcessMemory(handle, remote, ctypes.byref(value), size,
                                ctypes.byref(written))
            k.ReadProcessMemory(handle, remote + size, text, text_bytes,
                                ctypes.byref(written))
            return result, value, text.value
        finally:
            k.VirtualFreeEx(handle, remote, 0, 0x8000)
            k.CloseHandle(handle)

    def list_columns(self, listing, count=7):
        """Logical columns in insertion order: (heading, width)."""
        columns = []
        for index in range(count):
            column = LVCOLUMNW()
            column.mask = LVCF_WIDTH | LVCF_TEXT
            _result, column, text = self._send_struct(
                listing, LVM_GETCOLUMNW, index, column)
            columns.append((text, column.cx))
        return columns

    def column_order(self, listing):
        header = self.user.SendMessageW(listing, LVM_GETHEADER, 0, 0)
        count = self.user.SendMessageW(header, HDM_GETITEMCOUNT, 0, 0)
        k = self.kernel
        handle = self._remote(header)
        remote = k.VirtualAllocEx(handle, None, count * 4, 0x3000, 0x04)
        written = ctypes.c_size_t()
        values = (ctypes.c_int * count)()
        try:
            self.user.SendMessageW(header, HDM_GETORDERARRAY, count, remote)
            k.ReadProcessMemory(handle, remote, values, count * 4,
                                ctypes.byref(written))
            return list(values)
        finally:
            k.VirtualFreeEx(handle, remote, 0, 0x8000)
            k.CloseHandle(handle)

    def list_item(self, listing, row, subitem):
        """(text, image index) for one ListView cell."""
        item = LVITEMW()
        item.mask = LVIF_TEXT | LVIF_IMAGE
        item.iItem = row
        item.iSubItem = subitem
        _result, item, text = self._send_struct(
            listing, LVM_GETITEMW, row, item)
        return text, item.iImage


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "native preview unavailable")
class NativeMainLayoutTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(
            tempfile.TemporaryDirectory(prefix="mydm-layout-")))
        self.env = dict(os.environ, LOCALAPPDATA=str(self.root),
                        APPDATA=str(self.root), USERPROFILE=str(self.root),
                        MYDM_NATIVE_ISOLATED_INSTANCE="1")
        self.db = self.root / "MyDM" / "native-preview.sqlite3"
        self.db.parent.mkdir()
        subprocess.run((EXE, "--recover", self.db), env=self.env,
                       check=True, timeout=15)
        self.win = Win32()

    def seed(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("DELETE FROM native_queues")
            conn.execute("INSERT INTO native_queues(name,max_active,running) "
                         "VALUES('Default',3,0)")
            conn.execute("INSERT INTO native_queues(name,max_active,running) "
                         "VALUES('Slow',1,1)")
            rows = [
                ("alpha.mp4", "Documents", "Default", "paused", 100, 1),
                ("beta.mp4", "General", "Slow", "paused", 100, 2),
                ("gamma.mp3", "General", "Default", "paused", 100, 3),
                ("delta.zip", "Compressed", "Default", "paused", 100, 4),
                ("done.bin", "General", "Default", "completed", 100, 5),
            ]
            conn.executemany(
                "INSERT INTO native_jobs(url,filename,path,status,category,"
                "size,queue,created_at) VALUES(?,?,?,?,?,?,?,?)",
                [("https://example.test/" + name, name,
                  str(self.root / name), status, category, size, queue, created)
                 for name, category, queue, status, size, created in rows])
            projects = [{"name": "Images", "files": [
                {"url": "https://example.test/a.png"},
                {"url": "https://example.test/b.png"}]}]
            conn.execute("INSERT INTO native_settings(key,value) "
                         "VALUES('grabber_projects_v1',?)",
                         (json.dumps(projects),))
            conn.commit()

    def setting(self, key):
        with closing(sqlite3.connect(self.db)) as conn:
            row = conn.execute("SELECT value FROM native_settings "
                               "WHERE key=?", (key,)).fetchone()
            return row[0] if row else None

    def launch(self):
        proc = subprocess.Popen((str(EXE),), env=self.env)
        self.addCleanup(
            lambda p=proc: (p.kill(), p.wait()) if p.poll() is None else None)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            window = self.win.class_window_for_pid(
                "MyDMNativePreview", proc.pid)
            if window and self.win.visible(window):
                listing = self.win.user.GetDlgItem(window, 103)
                if (listing and self.win.user.SendMessageW(
                        listing, LVM_GETITEMCOUNT, 0, 0) > 0):
                    # WM_SIZE runs during ShowWindow; let the bands settle.
                    time.sleep(.15)
                    return proc, window
            time.sleep(.05)
        self.fail("isolated preview did not appear")

    def wait(self, predicate, message, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.03)
        self.fail(message)

    def select_tree(self, window, index):
        tree = self.win.user.GetDlgItem(window, 106)
        item = self.win.user.SendMessageW(tree, TVM_GETNEXTITEM, TVGN_ROOT, 0)
        for _ in range(index):
            item = self.win.user.SendMessageW(
                tree, TVM_GETNEXTITEM, TVGN_NEXTVISIBLE, item)
            self.assertTrue(item)
        self.win.user.SendMessageW(tree, TVM_SELECTITEM, TVGN_CARET, item)

    def count(self, window):
        return self.win.user.SendMessageW(
            self.win.user.GetDlgItem(window, 103), LVM_GETITEMCOUNT, 0, 0)

    def selected(self, window):
        return self.win.user.SendMessageW(
            self.win.user.GetDlgItem(window, 103), LVM_GETNEXTITEM, -1,
            LVNI_SELECTED)

    def test_bands_topology_and_queue_filtering(self):
        self.seed()
        _proc, window = self.launch()
        w = self.win
        tree = w.user.GetDlgItem(window, 106)
        listing = w.user.GetDlgItem(window, 103)
        details = w.user.GetDlgItem(window, 107)
        status = w.user.GetDlgItem(window, 108)
        search = w.user.GetDlgItem(window, 130)
        url_edit = w.user.GetDlgItem(window, 101)
        self.assertTrue(all((tree, listing, details, status, search, url_edit)))

        # Normal mode has no permanent URL/search row and Details is hidden.
        self.assertFalse(w.visible(search))
        self.assertFalse(w.visible(url_edit))
        self.assertFalse(w.visible(details))
        self.assertTrue(w.visible(tree))
        self.assertTrue(w.visible(status))

        # Geometry bands (logical 96-DPI units; the test process is
        # DPI-unaware so Win32 virtualizes the preview's rectangles).
        width, height = w.client(window)
        tree_x, tree_y, tree_w, _ = w.rect(tree, window)
        list_x, list_y, _, list_h = w.rect(listing, window)
        _status_x, status_y, _, status_h = w.rect(status, window)
        # One-pixel tolerance: the test process is DPI-unaware and Win32
        # virtualizes the preview's rectangles, which can round at the
        # monitor scale.
        # Tk scales the band and sidebar, but its pack margins are physical.
        self.assertGreater(tree_x, 0)
        self.assertLess(tree_x + tree_w, list_x)
        self.assertGreater(list_y, 60)
        self.assertAlmostEqual(tree_y, list_y + 24, delta=1)  # heading row
        self.assertGreaterEqual(status_y + status_h, height - 8)
        self.assertLessEqual(list_y + list_h, status_y + 1)

        # Python sidebar topology/order/labels, including the queue state
        # and the grabber project file count.
        items = w.tree_items(_proc, tree)
        self.assertEqual(
            [label for _handle, _depth, label in items],
            ["All Downloads", "Compressed", "Documents", "Music", "Programs",
             "Video", "Unfinished", "Finished", "Grabber projects",
             "Images (2)", "Queues", "Main (3) \u00b7 Stopped",
             "Slow (1) \u00b7 Running"])
        self.assertEqual([depth for _h, depth, _l in items],
                         [0, 1, 1, 1, 1, 1, 0, 0, 0, 1, 0, 1, 1])

        # Persisted categories win over extension guesses; legacy General
        # rows fall back deterministically (mp4 -> Video, mp3 -> Music).
        self.select_tree(window, 2)  # Documents
        self.assertEqual(self.count(window), 1)
        self.select_tree(window, 5)  # Video
        self.assertEqual(self.count(window), 1)
        self.select_tree(window, 3)  # Music
        self.assertEqual(self.count(window), 1)
        self.select_tree(window, 1)  # Compressed
        self.assertEqual(self.count(window), 1)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT category FROM native_jobs WHERE filename='alpha.mp4'"
            ).fetchone()[0], "Documents")

        # Queue nodes filter by persisted row queue.
        self.select_tree(window, 12)  # Slow
        self.assertEqual(self.count(window), 1)
        self.assertEqual(self.setting("selected_queue"), "Slow")
        self.select_tree(window, 11)  # Main (Default)
        # The completed member was detached from its queue at startup.
        self.assertEqual(self.count(window), 3)
        self.select_tree(window, 10)  # Queues root shows everything
        self.assertEqual(self.count(window), 5)
        self.select_tree(window, 7)   # Finished
        self.assertEqual(self.count(window), 1)
        self.select_tree(window, 6)   # Unfinished
        self.assertEqual(self.count(window), 4)

    def test_physical_geometry_matches_window_dpi(self):
        """Sidebar/ListView rects in physical pixels match px_at(logical, dpi).

        The default process is DPI-unaware, so Win32 virtualizes
        GetWindowRect to 96-DPI units and the band assertions above cannot
        tell a correctly scaled layout from an unscaled one. Under a scoped
        per-monitor-v2 awareness context the rectangles are physical and
        must equal native/main.cpp's WM_SIZE math (PX = px_at(v, dpi)).
        """
        self.seed()
        _proc, window = self.launch()
        w = self.win
        tree = w.user.GetDlgItem(window, 106)
        listing = w.user.GetDlgItem(window, 103)
        with scoped_dpi_awareness():
            dpi = w.user.GetDpiForWindow(window)
            tree_rect = w.rect(tree, window)
            list_rect = w.rect(listing, window)
            width, height = w.client(window)
            tile = w.rect(w.user.GetDlgItem(window, 102), window)
            pickers = [w.rect(w.user.GetDlgItem(window, i), window) for i in (266, 267)]
            work = wintypes.RECT()
            self.assertTrue(w.user.SystemParametersInfoW(48, 0, ctypes.byref(work), 0))
        self.assertGreaterEqual(dpi, 96)
        px = lambda logical: expected_px(logical, dpi)
        # The Win32 menu is outside the client; Tk's 22-unit menu is inside.
        self.assertAlmostEqual(width, max(px(620), min(px(875),
                               work.right - work.left - px(40))), delta=1)
        self.assertAlmostEqual(height + px(22), max(px(330), min(px(465),
                               work.bottom - work.top - px(80))), delta=2)
        self.assertEqual(tile[3], px(54))
        self.assertAlmostEqual(2 * tile[1] + tile[3], px(60), delta=1)
        for picker in pickers:
            self.assertEqual(picker[1:], (tile[1], px(16), tile[3]))
        self.assertEqual(tree_rect[0], 6)
        self.assertEqual(tree_rect[2], px(172) - 4)
        self.assertEqual(list_rect[0], px(172) + 8)
        self.assertEqual(list_rect[1], px(60) + 5)
        self.assertAlmostEqual(tree_rect[1] - list_rect[1],
                               expected_px(24, dpi), delta=1)
        self.assertEqual(list_rect[2], width - list_rect[0] - 4)

    def test_toggles_reflow_and_persist(self):
        self.seed()
        proc, window = self.launch()
        w = self.win
        tree = w.user.GetDlgItem(window, 106)
        listing = w.user.GetDlgItem(window, 103)
        details = w.user.GetDlgItem(window, 107)

        def list_rect():
            return w.rect(listing, window)

        before = list_rect()
        self.assertGreater(before[0], 170)
        w.user.PostMessageW(window, WM_COMMAND, ID_TOGGLE_CATEGORIES, 0)
        self.wait(lambda: not w.visible(tree) and
                  0 < list_rect()[0] <= 4,
                  "hiding the sidebar did not reflow the list")
        self.assertEqual(self.setting("show_categories"), "0")
        hidden_height = list_rect()[3]
        w.user.PostMessageW(window, WM_COMMAND, ID_DETAILS_TOGGLE, 0)
        self.wait(lambda: w.visible(details),
                  "Details toggle did not show the panel")
        self.assertLess(list_rect()[3], hidden_height)
        self.assertEqual(self.setting("show_details"), "1")

        # Settings are written immediately; a fresh process restores them.
        proc.kill()
        proc.wait()
        _proc2, window2 = self.launch()
        tree2 = w.user.GetDlgItem(window2, 106)
        details2 = w.user.GetDlgItem(window2, 107)
        self.assertFalse(w.visible(tree2))
        self.assertTrue(w.visible(details2))
        w.user.PostMessageW(window2, WM_COMMAND, ID_TOGGLE_CATEGORIES, 0)
        w.user.PostMessageW(window2, WM_COMMAND, ID_DETAILS_TOGGLE, 0)
        self.wait(lambda: w.visible(tree2) and not w.visible(details2),
                  "re-showing the sidebar / hiding Details failed")
        self.assertEqual(self.setting("show_categories"), "1")
        self.assertEqual(self.setting("show_details"), "0")

    def test_ctrl_f_prompt_and_f3_walk_the_displayed_rows(self):
        with closing(sqlite3.connect(self.db)) as conn:
            for index, name in enumerate(("alpha.bin", "beta.bin",
                                          "alphabet.bin")):
                conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,"
                    "created_at) VALUES(?,?,?,'paused',?)",
                    ("https://example.test/" + name, name,
                     str(self.root / name), index + 1))
            conn.commit()
        _proc, window = self.launch()
        w = self.win
        w.user.PostMessageW(window, WM_COMMAND, ID_FIND, 0)
        def find_prompt():
            return w.class_window_for_pid("MyDMNativePrompt", _proc.pid)
        prompt = self.wait(find_prompt, "Ctrl-F did not open the Find prompt")
        edit = w.user.GetDlgItem(prompt, 201)
        self.assertTrue(edit)
        w.text(edit, "alpha")
        readback = ctypes.create_unicode_buffer(64)
        w.user.SendMessageW(edit, 0x000D, 64,  # WM_GETTEXT
                            ctypes.cast(readback, ctypes.c_void_p).value)
        self.assertEqual(readback.value, "alpha")
        w.user.PostMessageW(prompt, WM_COMMAND, 202, 0)  # OK
        def selection():
            index = self.selected(window)
            return (index,) if index >= 0 else None
        first, = self.wait(selection, "Find did not select a match")
        self.assertIn(first, (0, 2))
        w.user.PostMessageW(window, WM_COMMAND, ID_FIND_NEXT, 0)
        def next_selection():
            index = self.selected(window)
            return (index,) if index not in (-1, first) else None
        second, = self.wait(next_selection, "F3 did not move to the next match")
        self.assertIn(second, (0, 2))
        w.user.PostMessageW(window, WM_COMMAND, ID_FIND_NEXT, 0)
        self.wait(lambda: self.selected(window) == first,
                  "F3 did not wrap back to the first match")

    def seed_jobs(self, rows):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executemany(
                "INSERT INTO native_jobs(url,filename,path,status,size,done,"
                "description,created_at,started_at,last_attempt_at) "
                "VALUES(?,?,?,'paused',?,?,?,?,?,?)", rows)
            conn.commit()

    def match_dpi(self, widths, logical):
        """Find the layout DPI whose MulDiv widths match every column."""
        for dpi in (96, 120, 144, 192):
            if [expected_px(value, dpi) for value in logical] == widths:
                return dpi
        self.fail(f"column widths {widths} do not match logical {logical}")

    def test_column_model_names_order_widths_and_row_values(self):
        started, attempted = 1700000000, 1700100000
        self.seed_jobs([
            ("https://example.test/movie.mp4", "movie.mp4",
             str(self.root / "movie.mp4"), 100, 50, "stored description",
             1, started, attempted)])
        _proc, window = self.launch()
        w = self.win
        listing = w.user.GetDlgItem(window, 103)

        columns = w.list_columns(listing)
        self.assertEqual([heading for heading, _width in columns],
                         COLUMN_HEADINGS)
        self.assertEqual(w.column_order(listing), list(range(7)))
        self.match_dpi([width for _heading, width in columns],
                       DEFAULT_WIDTHS)

        # Last Try Date prefers the persisted last attempt, then
        # started_at, then created_at; Status is the percentage while
        # paused/downloading; Description is the stored value.
        expected_date = time.strftime("%b %d %H:%M",
                                      time.localtime(attempted))
        self.assertEqual(w.list_item(listing, 0, 2)[0], "50.00%")
        self.assertEqual(w.list_item(listing, 0, 5)[0], expected_date)
        self.assertEqual(w.list_item(listing, 0, 6)[0], "stored description")

    def test_legacy_nine_column_settings_migrate_without_data_loss(self):
        old = {
            "column_order": "2,1,0,5,6,3,4,7,8",
            "hidden_columns": "5,6,8",
            "column_widths": json.dumps({"0": 250, "1": 90, "5": 110,
                                         "6": 100}),
            "sort_column": "6",
            "sort_ascending": "0",
        }
        with closing(sqlite3.connect(self.db)) as conn:
            for key, value in old.items():
                conn.execute("INSERT OR REPLACE INTO native_settings(key,value)"
                             " VALUES(?,?)", (key, value))
            conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,category,"
                "description,source_url,size,done,created_at) "
                "VALUES('https://example.test/legacy.mp4','legacy.mp4',?,"
                "'paused','Video','kept description','https://ref.test/',"
                "100,25,5)", (str(self.root / "legacy.mp4"),))
            conn.commit()
        _proc, window = self.launch()
        w = self.win
        listing = w.user.GetDlgItem(window, 103)
        self.wait(lambda: self.setting("column_layout_version") == "python7_v1",
                  "legacy layout was not migrated")
        self.assertEqual(json.loads(self.setting("column_order")),
                         ["name", "status", "size", "rate", "eta", "date",
                          "desc"])
        self.assertEqual(json.loads(self.setting("column_visible")),
                         ["name", "status", "size", "date", "desc"])
        widths = json.loads(self.setting("column_widths"))
        self.assertEqual([widths[key] for key in COLUMN_KEYS],
                         [250, 90, 60, 100, 110, 80, 180])
        self.assertEqual(self.setting("sort_column"), "added")
        self.assertEqual(self.setting("sort_ascending"), "0")
        # Live header follows the migrated order and hides rate/eta.
        self.assertEqual(w.column_order(listing), [0, 2, 1, 4, 3, 5, 6])
        live = [width for _heading, width in w.list_columns(listing)]
        self.match_dpi([live[index] for index in (0, 1, 2, 5, 6)],
                       [250, 90, 60, 80, 180])
        self.assertEqual(live[4], 0)  # Transfer rate hidden
        self.assertEqual(live[3], 0)  # Time left hidden
        # The pre-Python7 preferences are preserved, not deleted.
        for key, value in old.items():
            self.assertEqual(self.setting("pre_python7_" + key), value)
        # Retired columns do not lose the underlying job data.
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute(
                "SELECT category,description,source_url FROM native_jobs "
                "WHERE filename='legacy.mp4'").fetchone(),
                ("Video", "kept description", "https://ref.test/"))

        # Restart with the migrated settings: idempotent, no re-translation.
        _proc.kill()
        _proc.wait()
        _proc2, window2 = self.launch()
        listing2 = w.user.GetDlgItem(window2, 103)
        self.assertEqual(w.column_order(listing2), [0, 2, 1, 4, 3, 5, 6])
        self.assertEqual(json.loads(self.setting("column_order")),
                         ["name", "status", "size", "rate", "eta", "date",
                          "desc"])
        self.assertEqual(self.setting("pre_python7_column_order"),
                         old["column_order"])

    def test_all_arrange_sort_keys_persist(self):
        self.seed_jobs([
            ("https://example.test/a.zip", "a.zip",
             str(self.root / "a.zip"), 10, 0, "", 1, 0, 0),
            ("https://example.test/b.zip", "b.zip",
             str(self.root / "b.zip"), 20, 0, "", 2, 0, 0)])
        proc, window = self.launch()
        w = self.win
        for index, key in enumerate(ARRANGE_KEYS):
            w.user.PostMessageW(window, WM_COMMAND, ID_ARRANGE_FIRST + index, 0)
            self.wait(lambda k=key: self.setting("sort_column") == k,
                      f"Arrange files did not select {key}")
        # Repeating the active key reverses it; Descending toggles back.
        w.user.PostMessageW(window, WM_COMMAND, ID_ARRANGE_FIRST + 1, 0)
        self.wait(lambda: self.setting("sort_column") == "name",
                  "a new sort key was not selected")
        self.assertEqual(self.setting("sort_ascending"), "1")
        w.user.PostMessageW(window, WM_COMMAND, ID_ARRANGE_FIRST + 1, 0)
        self.wait(lambda: self.setting("sort_ascending") == "0",
                  "repeating the active sort key did not reverse")
        w.user.PostMessageW(window, WM_COMMAND, ID_ARRANGE_DESCENDING, 0)
        self.wait(lambda: self.setting("sort_ascending") == "1",
                  "Descending did not toggle the direction")
        proc.kill()
        proc.wait()
        _proc2, _window2 = self.launch()
        self.assertEqual(self.setting("sort_column"), "name")
        self.assertEqual(self.setting("sort_ascending"), "1")

    def test_row_icon_image_list_lifecycle(self):
        self.seed_jobs([
            ("https://example.test/a.mp4", "a.mp4", str(self.root / "a.mp4"),
             1, 0, "", 1, 0, 0),
            ("https://example.test/b.mp4", "b.mp4", str(self.root / "b.mp4"),
             1, 0, "", 2, 0, 0),
            ("https://example.test/c.png", "c.png", str(self.root / "c.png"),
             1, 0, "", 3, 0, 0),
            ("https://example.test/d.zzz", "d.zzz", str(self.root / "d.zzz"),
             1, 0, "", 4, 0, 0)])
        _proc, window = self.launch()
        w = self.win
        listing = w.user.GetDlgItem(window, 103)
        image_list = w.user.SendMessageW(listing, LVM_GETIMAGELIST,
                                         LVSIL_SMALL, 0)
        self.assertTrue(image_list, "download list has no image list")
        indexes = [w.list_item(listing, row, 0)[1] for row in range(4)]
        self.assertTrue(all(index >= 0 for index in indexes), indexes)
        self.assertEqual(indexes[0], indexes[1])  # cached per extension
        self.assertNotEqual(indexes[0], indexes[2])  # video vs image art
        self.assertGreaterEqual(indexes[3], 0)  # fallback, not -1
        # The list is DPI-bound and released with the window.
        source = (pathlib.Path(__file__).resolve().parents[1] /
                  "native" / "main.cpp").read_text(encoding="utf-8")
        self.assertIn("int pixel = icon_px_for_dpi(dpi);", source)
        self.assertIn("ImageList_Destroy(app->tree_images);", source)
        self.assertIn("ImageList_Destroy(app->list_images);", source)
        self.assertIn("app->row_icon_cache.clear();", source)


if __name__ == "__main__":
    unittest.main()
