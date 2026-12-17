"""Self-contained installer behavior without modifying the actual machine."""

import os
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from tools import mydm_installer as setup
from tools import install_record
from tools import mydm_uninstaller as uninstaller


class InstallerTests(unittest.TestCase):
    def test_program_files_is_default_and_progress_reports_files(self):
        self.assertEqual(setup.DEFAULT_INSTALL_DIR,
                         os.path.join(setup.PROGRAM_FILES, "MyDM"))
        with tempfile.TemporaryDirectory() as directory:
            package = os.path.join(directory, "app.zip")
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("MyDM.exe", b"x" * 1024)
                archive.writestr("_internal/a.dll", b"y" * 1024)
            updates = []
            destination = os.path.join(directory, "MyDM")
            setup.safe_extract(package, destination,
                               lambda value, detail: updates.append((value, detail)))
            self.assertEqual(updates[-1][0], 1)
            self.assertTrue(any("a.dll" in detail for _, detail in updates))
            self.assertTrue(os.path.isfile(os.path.join(destination, "MyDM.exe")))

    def test_install_creates_start_menu_shortcut_if_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            package = os.path.join(directory, "MyDM-1.0.2.zip")
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("MyDM.exe", b"app")
            helper = os.path.join(directory, "MyDMUpdater.exe")
            with open(helper, "wb") as output:
                output.write(b"helper")
            with open(os.path.join(directory, "MyDMUninstall.exe"), "wb") as output:
                output.write(b"uninstaller")
            start = os.path.join(directory, "menu")
            destination = os.path.join(directory, "install")
            shortcuts = []
            with patch.object(setup, "require_admin"), \
                 patch.object(setup, "stop_processes"), \
                 patch.object(setup, "find_payload",
                              return_value=(package, helper, "1.0.2")), \
                 patch.object(setup, "START_MENU_DIR", start), \
                 patch.object(setup, "LOCAL_DATA", directory), \
                 patch.object(setup, "set_autostart"), \
                 patch.object(install_record, "registered", return_value=None), \
                 patch.object(install_record, "write"), \
                 patch.object(setup, "payload_dir", return_value=directory), \
                 patch.object(setup, "create_shortcut",
                              side_effect=lambda *args: shortcuts.append(args)):
                setup.install(destination, shortcut=False, start_menu=True, host=False,
                              autostart=False, launch=False, extension_id="a" * 32)
            self.assertEqual(shortcuts[0][0], os.path.join(start, "MyDM.lnk"))
            self.assertEqual(shortcuts[1][0], os.path.join(start, "Uninstall MyDM.lnk"))
            self.assertTrue(os.path.isfile(os.path.join(destination, "MyDM.exe")))
            self.assertTrue(os.path.isfile(os.path.join(destination, "MyDMUpdater.exe")))

    def test_completion_button_grows_window_so_finish_is_visible(self):
        try:
            import tkinter as tk
            from tkinter import ttk
            root = tk.Tk()
        except Exception as exc:  # pragma: no cover - no display in CI
            self.skipTest(f"no graphical display: {exc}")
        frame = ttk.Frame(root, padding=6)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Installing...").pack(anchor="w")
        root.deiconify()
        try:
            setup.fit_window_to_content(root, margin_x=6, margin_y=6)
            root.update()
            before = root.winfo_height()
            with patch.object(setup, "fit_window_to_content",
                              wraps=setup.fit_window_to_content) as fit:
                button = setup.add_completion_button(frame, root, "Finish", lambda: None)
            self.assertTrue(button.winfo_exists())
            self.assertIn(button, frame.winfo_children())
            fit.assert_called_once()
            root.update()
            self.assertGreater(root.winfo_height(), before)
            self.assertTrue(button.winfo_ismapped())
        finally:
            root.destroy()

    def test_existing_install_needs_explicit_override_unless_newer(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "MyDM.exe"), "wb") as output:
                output.write(b"app")
            with open(os.path.join(directory, install_record.IDENTITY_FILE), "w") as output:
                output.write('{"product":"MyDM","version":"1.0.2"}')
            self.assertEqual(install_record.inspect(directory)["version"], "1.0.2")
            with patch.object(setup, "require_admin"), \
                 patch.object(setup, "find_payload",
                              return_value=("missing.zip", "missing.exe", "1.0.2")), \
                 patch.object(install_record, "registered", return_value=None), \
                 self.assertRaisesRegex(RuntimeError, "Select Overwrite"):
                setup.install(directory, shortcut=False, start_menu=False,
                              host=False, autostart=False, launch=False,
                              extension_id="a" * 32)
            self.assertLess(install_record.version_parts("1.0.2"),
                            install_record.version_parts("1.0.3"))

    def test_uninstaller_can_keep_or_remove_settings(self):
        for keep in (True, False):
            with self.subTest(keep=keep), tempfile.TemporaryDirectory() as directory:
                installed = os.path.join(directory, "installed")
                os.mkdir(installed)
                with open(os.path.join(installed, "MyDM.exe"), "wb") as output:
                    output.write(b"app")
                roaming = os.path.join(directory, "roaming", "MyDM")
                os.makedirs(roaming)
                with open(os.path.join(roaming, "config.json"), "w") as output:
                    output.write("{}")
                with patch.object(uninstaller, "LOCAL_DATA", directory), \
                     patch.object(uninstaller, "APP_DATA", roaming), \
                     patch.object(uninstaller, "START_MENU", os.path.join(directory, "menu")), \
                     patch.object(uninstaller, "unregister_host"), \
                     patch.object(uninstaller, "_remove_file"), \
                     patch.object(install_record, "remove"), \
                     patch.object(uninstaller.sys, "platform", "linux"):
                    uninstaller.uninstall(installed, keep_settings=keep)
                self.assertFalse(os.path.exists(installed))
                self.assertEqual(os.path.isdir(roaming), keep)


if __name__ == "__main__":
    unittest.main()
