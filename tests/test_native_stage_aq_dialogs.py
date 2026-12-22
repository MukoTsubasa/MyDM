"""Live dialog interactions in an isolated native preview profile."""

import ctypes
from ctypes import wintypes
import json
import os
import sqlite3
import unittest
from contextlib import closing

if __package__:
    from . import test_native_main_layout as layout
else:
    import test_native_main_layout as layout


class TabItem(ctypes.Structure):
    _fields_ = [
        ("mask", wintypes.UINT), ("state", wintypes.DWORD),
        ("state_mask", wintypes.DWORD), ("pszText", wintypes.LPWSTR),
        ("cchTextMax", ctypes.c_int), ("image", ctypes.c_int),
        ("param", wintypes.LPARAM),
    ]


@unittest.skipUnless(os.name == "nt" and layout.EXE.is_file(), "preview unavailable")
class SecondaryDialogTests(unittest.TestCase):
    # Share the existing disposable job fixture without inheriting its tests.
    seed = layout.NativeMainLayoutTests.seed
    launch = layout.NativeMainLayoutTests.launch
    wait = layout.NativeMainLayoutTests.wait
    setting = layout.NativeMainLayoutTests.setting

    def setUp(self):
        layout.NativeMainLayoutTests.setUp(self)
        self.seed()
        self.proc, self.main = self.launch()
        self.u = self.win.user
        self.u.IsWindowEnabled.argtypes = (wintypes.HWND,)
        self.u.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)

    def command(self, window, command):
        self.assertTrue(self.u.PostMessageW(window, layout.WM_COMMAND, command, 0))

    def control_text(self, dlg, control_id):
        control = self.u.GetDlgItem(dlg, control_id)
        self.assertTrue(control)
        text = ctypes.create_unicode_buffer(4096)
        self.u.SendMessageW(control, 0x000D, len(text), ctypes.addressof(text))
        return text.value

    def dialog(self, name):
        def lookup():
            hwnd = self.u.FindWindowW("MyDMNative" + name, None)
            if hwnd and self.win.pid(hwnd) == self.proc.pid and self.win.visible(hwnd):
                return hwnd
        return self.wait(lookup, f"{name} did not open")

    def tabs(self, hwnd, control_id, expected, page):
        tab = self.u.GetDlgItem(hwnd, control_id)
        self.assertTrue(tab)
        count = self.u.SendMessageW(tab, 0x1304, 0, 0)  # TCM_GETITEMCOUNT
        labels = [self.win._send_struct(tab, 0x133C, i, TabItem(mask=1))[2]
                  for i in range(count)]  # TCM_GETITEMW
        self.assertEqual(labels, expected)
        for _ in range(page):
            self.u.SendMessageW(tab, 0x100, 0x27, 0)  # VK_RIGHT notifies parent
        self.assertEqual(self.u.SendMessageW(tab, 0x130B, 0, 0), page)

    def test_scheduler_files_and_textual_apply_state(self):
        self.command(self.main, 218)
        dlg = self.dialog("SchedulerDialog")
        self.tabs(dlg, 6030, ["Schedule", "Files in the queue"], 1)
        jobs = self.u.GetDlgItem(dlg, 6022)
        self.assertTrue(self.win.visible(jobs))
        self.assertEqual([c[0] for c in self.win.list_columns(jobs, 4)],
                         ["File Name", "Size", "Status", "Time left"])
        self.assertEqual(self.u.SendMessageW(jobs, layout.LVM_GETITEMCOUNT, 0, 0), 3)
        apply = self.u.GetDlgItem(dlg, 6026)
        limit = self.u.GetDlgItem(dlg, 6020)
        self.assertFalse(self.u.IsWindowEnabled(apply))
        self.win.text(limit, "03")
        self.assertTrue(self.u.IsWindowEnabled(apply))
        self.win.text(limit, "3")
        self.assertFalse(self.u.IsWindowEnabled(apply))
        self.command(dlg, 6027)
        self.wait(lambda: self.u.IsWindowEnabled(self.main), "Scheduler did not close")

    def logins(self):
        self.command(self.main, 217)
        dlg = self.dialog("OptionsDialog")
        self.tabs(dlg, 5001, ["General", "File Types", "Connection", "Save To",
                             "Downloads", "HTTP Proxy", "Site Logins", "Sounds"], 6)
        listing = self.u.GetDlgItem(dlg, 5024)
        self.assertTrue(self.win.visible(listing))
        self.assertEqual([c[0] for c in self.win.list_columns(listing, 2)],
                         ["Site URL", "User"])
        for control_id in (5002, 5003):
            self.win.text(self.u.GetDlgItem(dlg, control_id), str(self.root))
        return dlg, listing

    def test_default_options_require_chunk_folder(self):
        self.command(self.main, 217)
        dlg = self.dialog("OptionsDialog")
        self.win.text(self.u.GetDlgItem(dlg, 5002), str(self.root))
        self.win.text(self.u.GetDlgItem(dlg, 5003), "")
        self.u.SendMessageW(dlg, layout.WM_COMMAND, 5029, 0)
        self.assertIn("Chunk temporary folder cannot be empty", self.control_text(dlg, 5031))
        self.assertFalse(self.u.IsWindowEnabled(self.main))
        self.assertIsNone(self.setting("allow_empty_chunk_folder"))
        self.command(dlg, 5030)

    def test_windows_proxy_import_is_read_only_until_ok(self):
        import winreg
        self.command(self.main, 217)
        dlg = self.dialog("OptionsDialog")
        original = self.setting("proxy_url")
        sentinel = "fixture.invalid:8090"
        expected = sentinel
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
                enabled, kind = winreg.QueryValueEx(key, "ProxyEnable")
                if kind == winreg.REG_DWORD and enabled:
                    value, kind = winreg.QueryValueEx(key, "ProxyServer")
                    if kind == winreg.REG_SZ and value and len(value.encode("utf-16-le")) < 4096:
                        expected = value
        except OSError:
            pass
        self.win.text(self.u.GetDlgItem(dlg, 5011), sentinel)
        self.u.SendMessageW(dlg, layout.WM_COMMAND, 5032, 0)
        self.assertTrue(self.control_text(dlg, 5011) == expected,
                        "The edit did not reflect Windows proxy enablement")
        self.command(dlg, 5030)
        self.wait(lambda: self.u.IsWindowEnabled(self.main), "Options did not close")
        self.assertEqual(self.setting("proxy_url"), original)

    def test_advanced_values_and_migrated_sounds_survive_options_ok(self):
        sounds = {"completed": str(self.root / "done.wav"),
                  "error": str(self.root / "error.wav")}
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                         "VALUES('sounds',?)", (json.dumps(sounds),))
            conn.commit()
        self.command(self.main, 217)
        dlg = self.dialog("OptionsDialog")
        self.win.text(self.u.GetDlgItem(dlg, 5002), str(self.root))
        self.win.text(self.u.GetDlgItem(dlg, 5003), "")
        self.command(dlg, 5033)
        advanced = self.dialog("AdvancedOptions")
        self.win.text(self.u.GetDlgItem(advanced, 5201), "5")
        self.u.SendMessageW(self.u.GetDlgItem(advanced, 5209), 0x00F1, 1, 0)
        self.command(advanced, 5207)
        self.wait(lambda: self.u.IsWindowEnabled(dlg), "Advanced did not close")
        self.command(dlg, 5029)
        self.wait(lambda: self.u.IsWindowEnabled(self.main), "Options did not close")
        self.u.SendMessageW(self.main, 0, 0, 0)
        self.assertEqual(self.setting("max_concurrent"), "5")
        self.assertEqual(json.loads(self.setting("sounds")), sounds)
        self.assertEqual(self.setting("allow_empty_chunk_folder"), "1")
        self.command(self.main, 217)
        dlg = self.dialog("OptionsDialog")
        self.command(dlg, 5033)
        advanced = self.dialog("AdvancedOptions")
        self.assertEqual(self.u.SendMessageW(
            self.u.GetDlgItem(advanced, 5209), 0x00F0, 0, 0), 1)
        self.command(advanced, 5208)
        self.wait(lambda: self.u.IsWindowEnabled(dlg), "Cancel did not return to Options")
        self.command(dlg, 5030)

    def add(self, dlg, listing, secret):
        self.command(dlg, 5027)
        for i, value in enumerate(("https://fixture.invalid", "test-user", secret)):
            prompt = self.dialog("Prompt")
            edit = self.u.GetDlgItem(prompt, 201)
            self.assertTrue(edit)
            self.assertEqual(bool(self.u.GetWindowLongW(edit, -16) & 0x20), i == 2)
            self.win.text(edit, value)
            self.command(prompt, 202)
            self.wait(lambda: not self.win.visible(prompt), "prompt did not close")
        self.wait(lambda: self.u.SendMessageW(
            listing, layout.LVM_GETITEMCOUNT, 0, 0) == 1, "login was not added")

    def test_site_login_cancel_save_and_replace_same_identity(self):
        def close(dlg, command):
            self.command(dlg, command)
            self.wait(lambda: not self.win.visible(dlg) and self.u.IsWindowEnabled(self.main),
                      "Options did not return to main")
            # The modal loop re-enables its parent before the caller commits
            # the settings. Wait for the UI thread to finish the command.
            self.u.SendMessageW(self.main, 0, 0, 0)

        def saved():
            stored = self.setting("site_logins_v1")
            self.assertIsNotNone(stored)
            self.assertNotIn("fixture-secret", stored)
            self.assertEqual(json.loads(self.setting("site_logins")),
                             [{"url": "https://fixture.invalid", "user": "test-user"}])
            entries = json.loads(stored)
            self.assertEqual(len(entries), 1)
            self.assertTrue(entries[0]["blob"])
            return entries[0]["blob"]

        dlg, listing = self.logins()
        self.add(dlg, listing, "fixture-secret-1")
        close(dlg, 5030)  # Cancel
        self.assertIsNone(self.setting("site_logins_v1"))
        dlg, listing = self.logins()
        self.add(dlg, listing, "fixture-secret-1")
        close(dlg, 5029)  # OK
        first = saved()
        dlg, listing = self.logins()
        self.u.SendMessageW(listing, 0x100, 0x24, 0)  # VK_HOME selects first row
        self.command(dlg, 5028)
        self.wait(lambda: self.u.SendMessageW(
            listing, layout.LVM_GETITEMCOUNT, 0, 0) == 0, "login was not removed")
        self.add(dlg, listing, "fixture-secret-2")
        close(dlg, 5029)
        self.assertNotEqual(saved(), first)
