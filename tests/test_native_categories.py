"""Native category routing and sidebar filtering in isolated profiles."""

import ctypes
import json
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   (pathlib.Path(__file__).resolve().parents[1] /
                    "native" / "out" / "MyDMNative.exe"))
BODY = b"category-routing-body\n" * 2048


class CategoryHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Range"):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "native preview unavailable")
class NativeCategoryParityTests(unittest.TestCase):
    def test_custom_rules_replace_defaults_and_filter_by_host_and_size(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), CategoryHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            db = root / "preview.sqlite3"
            self.assertEqual(subprocess.run(
                (str(EXE), "--recover", str(db)), timeout=15).returncode, 0)
            base = root / "Downloads"
            base.mkdir()
            rules = [
                {"name": "TooLarge", "folder": "Wrong", "extensions": "zip",
                 "domains": "127.0.0.1", "min_size": len(BODY) + 1},
                {"name": "OtherHost", "folder": "Wrong", "extensions": "zip",
                 "domains": "example.test"},
                {"name": "Custom", "folder": "Special\\Nested", "extensions": "zip",
                 "domains": "127.0.0.1", "min_size": len(BODY) - 1,
                 "max_size": len(BODY) + 1},
                {"name": "Unsafe", "folder": "..\\Escape",
                 "extensions": "pdf"},
            ]
            with closing(sqlite3.connect(db)) as connection:
                connection.execute(
                    "INSERT INTO native_settings(key,value) VALUES('categories',?)",
                    (json.dumps(rules),))
                for name in ("first.zip", "second.pdf"):
                    connection.execute(
                        "INSERT INTO native_jobs(url,filename,path,status,origin) "
                        "VALUES(?,?,?,'paused','manual')",
                        (f"http://127.0.0.1:{server.server_port}/{name}",
                         name, str(base / name)))
                connection.commit()
            for job_id in (1, 2):
                fixture_env = dict(os.environ, MYDM_NATIVE_ALLOW_PRIVATE_HOSTS="1")
                self.assertEqual(subprocess.run(
                    (str(EXE), "--resume", str(job_id), str(db)),
                    timeout=25, env=fixture_env).returncode, 0)
            with closing(sqlite3.connect(db)) as connection:
                paths = [pathlib.Path(row[0]) for row in connection.execute(
                    "SELECT path FROM native_jobs ORDER BY id")]
            self.assertEqual(paths, [base / "Special" / "Nested" / "first.zip",
                                     base / "second.pdf"])
            self.assertEqual(paths[0].read_bytes(), BODY)
            self.assertEqual(paths[1].read_bytes(), BODY)

    def test_resume_never_nests_a_row_already_in_its_category_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), CategoryHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            db = root / "preview.sqlite3"
            self.assertEqual(subprocess.run(
                (str(EXE), "--recover", str(db)), timeout=15).returncode, 0)
            video = root / "Downloads" / "Video"
            video.mkdir(parents=True)
            target = video / "clip.mp4"
            with closing(sqlite3.connect(db)) as connection:
                connection.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin) "
                    "VALUES(?,?,?,'paused','manual')",
                    (f"http://127.0.0.1:{server.server_port}/clip.mp4",
                     target.name, str(target)))
                connection.commit()
            fixture_env = dict(os.environ, MYDM_NATIVE_ALLOW_PRIVATE_HOSTS="1")
            self.assertEqual(subprocess.run(
                (str(EXE), "--resume", "1", str(db)),
                timeout=25, env=fixture_env).returncode, 0)
            self.assertEqual(target.read_bytes(), BODY)
            self.assertFalse((video / "Video").exists())
            with closing(sqlite3.connect(db)) as connection:
                filename, path = connection.execute(
                    "SELECT filename,path FROM native_jobs WHERE id=1"
                ).fetchone()
            self.assertEqual(filename, target.name)
            self.assertEqual(pathlib.Path(path), target)


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "native preview unavailable")
class NativeCategorySidebarTests(unittest.TestCase):
    def setUp(self):
        if __package__:
            from .test_native import find_preview_window
        else:
            from test_native import find_preview_window

        root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = dict(os.environ, LOCALAPPDATA=str(root), APPDATA=str(root),
                   USERPROFILE=str(root))
        self.db = root / "MyDM" / "native-preview.sqlite3"
        self.db.parent.mkdir()
        subprocess.run((EXE, "--recover", self.db), env=env, check=True, timeout=15)
        rows = [("bundle.ZST", "General"), ("legacy.bin", "Archives"),
                ("readme.PDF", "General"), ("talk.MP3.part", "General"),
                ("setup.msi", "General"), ("clip.MKV", "General"),
                ("manual.mp4", "Documents"), ("other.xyz", "General")]
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executemany(
                "INSERT INTO native_jobs(url,filename,path,status,category,size) "
                "VALUES('https://cdn.example.test/file',?,?,'paused',?,100)",
                [(name, str(root / name), category) for name, category in rows])
            conn.commit()
        with closing(sqlite3.connect(root / "MyDM" / "downloads.sqlite3")) as conn:
            conn.execute("CREATE TABLE downloads(filename,final_path,status,"
                         "total_size,bytes_downloaded,created_at,category)")
            conn.execute("INSERT INTO downloads VALUES('history.bin','',"
                         "'completed',10,10,1,'Music')")
            conn.commit()

        proc = subprocess.Popen((EXE, "--ui-test"), env=env)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
        user.GetDlgItem.restype = wintypes.HWND
        self.send = user.SendMessageW
        self.send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.send.restype = wintypes.LPARAM
        self.post = user.PostMessageW
        self.post.argtypes = self.send.argtypes
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.window = find_preview_window(user, proc.pid)
            if self.window:
                self.listing = user.GetDlgItem(self.window, 103)
                if self.listing and self.count() == 9:
                    break
            time.sleep(.05)
        else:
            self.fail("Isolated preview did not load mixed download history")
        self.tree = user.GetDlgItem(self.window, 106)
        self.search = user.GetDlgItem(self.window, 130)

    def count(self):
        return self.send(self.listing, 0x1004, 0, 0)  # LVM_GETITEMCOUNT

    def item(self, index):
        item = self.send(self.tree, 0x110A, 0, 0)  # TVGN_ROOT
        for _ in range(index):
            item = self.send(self.tree, 0x110A, 6, item)  # TVGN_NEXTVISIBLE
            self.assertTrue(item)
        return item

    def select(self, index, expected):
        self.send(self.tree, 0x110B, 9, self.item(index))  # TVM_SELECTITEM, TVGN_CARET
        self.assertEqual(self.count(), expected, f"sidebar row {index}")

    def test_click_default_categories_and_parent_groups(self):
        # Send a mouse click in the TreeView's physical client coordinates.
        dpi = ctypes.WinDLL("user32").SetThreadDpiAwarenessContext
        dpi.argtypes, dpi.restype = (ctypes.c_void_p,), ctypes.c_void_p
        old = dpi(-4)
        try:
            height = self.send(self.tree, 0x111C, 0, 0)  # TVM_GETITEMHEIGHT
            point = ((height + height // 2) << 16) | 70
            self.post(self.tree, 0x201, 1, point)
            self.post(self.tree, 0x202, 0, point)
            deadline = time.monotonic() + 3
            while self.count() != 2 and time.monotonic() < deadline:
                time.sleep(.02)
        finally:
            dpi(old)
        self.assertEqual(self.count(), 2)  # Compressed: .zst + Archives alias
        self.select(2, 2)  # Documents includes the explicitly classified MP4
        self.send(self.search, 0x102, ord("4"), 0)  # WM_CHAR: combine with Find
        self.assertEqual(self.count(), 1)
        self.send(self.search, 0x102, 8, 0)
        self.select(3, 2)  # Music includes Python history and the partial MP3
        self.select(4, 1)  # Programs
        self.select(5, 1)  # Video
        self.select(6, 8)  # Unfinished
        self.select(7, 1)  # Finished
        self.select(8, 0)  # Grabber projects
        self.select(9, 9)  # Queues
        self.select(0, 9)  # All Downloads

    def test_config_changes_reselect_by_name_and_refresh_rules(self):
        def configure(rules):
            with closing(sqlite3.connect(self.db)) as conn:
                conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                             "VALUES('categories',?)", (json.dumps(rules),))
                conn.commit()
            self.send(self.window, 0x8001, 0, 0)  # WM_UPDATED

        custom = {"name": "Samples", "folder": "Different", "extensions": ".XYZ",
                  "domains": "example.test", "min_size": 100}
        manual = {"name": "Documents"}
        configure([custom, manual])
        self.select(1, 1)
        configure([manual, custom])
        self.assertEqual(self.send(self.tree, 0x110A, 9, 0), self.item(2))
        self.assertEqual(self.count(), 1)
        configure([manual, dict(custom, min_size=101)])
        self.assertEqual(self.count(), 0)
        configure({"Video": {"extensions": "xyz"}, "Music": {}})
        self.assertEqual(self.send(self.tree, 0x110A, 9, 0), self.item(0))
        self.assertEqual(self.count(), 9)
        self.select(1, 1)
        self.select(2, 2)
        configure([])
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("INSERT INTO native_jobs(url,filename,path,status) "
                         "VALUES('https://example.test/new','new.wav',?,'paused')",
                         (str(self.db.parent / "new.wav"),))
            conn.commit()
        self.send(self.window, 0x8001, 0, 0)  # New queue count rebuilds the tree
        self.assertEqual(self.send(self.tree, 0x110A, 9, 0), self.item(3))
        self.assertEqual(self.count(), 3)


if __name__ == "__main__":
    unittest.main()
