"""Windows-only smoke tests for native/install.ps1 and native/uninstall.ps1.

Everything that can leak into a real machine is isolated: APPDATA,
LOCALAPPDATA and USERPROFILE point at a temporary directory and the Apps
entry lives under a unique HKCU test key. Nothing stops a process unless a
test explicitly passes -StopProcesses (none do).
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import uuid

if os.name == "nt":
    import winreg
else:
    winreg = None  # type: ignore[assignment]

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXTENSION_ID = "abcdefghijklmnopabcdefghijklmnop"
HOST = "com.mydm.host.test"


def run_powershell(*args, script=None, env=None, timeout=180):
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]
    if script is not None:
        cmd += ["-File", str(script)]
    cmd += [str(arg) for arg in args]
    return subprocess.run(cmd, capture_output=True, text=True, check=False,
                          env=env, timeout=timeout)


@unittest.skipUnless(
    os.name == "nt" and shutil.which("powershell"),
    "Windows with powershell on PATH is required")
class NativeInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mydm-native-installer-")
        self.addCleanup(self.temp.cleanup)
        self.base = pathlib.Path(self.temp.name)
        self.appdata = self.base / "Roaming"
        self.localappdata = self.base / "Local"
        self.home = self.base / "Home"
        for directory in (self.appdata, self.localappdata, self.home,
                          self.home / "Desktop"):
            directory.mkdir(parents=True, exist_ok=True)
        self.env = os.environ.copy()
        self.env.update(APPDATA=str(self.appdata),
                        LOCALAPPDATA=str(self.localappdata),
                        USERPROFILE=str(self.home))

        self.payload = self.base / "payload"
        for name in ("extension", "firefox_extension"):
            (self.payload / name).mkdir(parents=True, exist_ok=True)
        (self.payload / "MyDM.exe").write_bytes(b"native exe payload")
        (self.payload / "MyDMDetachedUpdater.exe").write_bytes(b"updater payload")
        (self.payload / "extension" / "manifest.json").write_text(
            '{"manifest_version": 3}', encoding="utf-8")
        (self.payload / "firefox_extension" / "manifest.json").write_text(
            '{"manifest_version": 2}', encoding="utf-8")
        (self.payload / "mydm-install.json").write_text(
            '{"product": "MyDM"}', encoding="utf-8")

        self.install_dir = self.base / "Installed MyDM"
        self.reg_root = r"HKCU:\Software\MyDMInstallerTest" + uuid.uuid4().hex
        self.reg_path = self.reg_root[len("HKCU:\\"):]
        self.addCleanup(self.remove_test_registry_key)
        self.addCleanup(self.remove_test_host_keys)

    def remove_test_host_keys(self):
        for browser in ("Google\\Chrome", "Microsoft\\Edge", "Mozilla"):
            path = "Software\\" + browser + "\\NativeMessagingHosts\\" + HOST
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                pass

    # -- helpers ---------------------------------------------------------
    def remove_test_registry_key(self):
        def delete_tree(path):
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                return
            index = 0
            while True:
                try:
                    child = winreg.EnumKey(key, index)
                except OSError:
                    break
                delete_tree(path + "\\" + child)
                index += 1
            winreg.CloseKey(key)
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
            except OSError:
                pass
        delete_tree(self.reg_path)

    def install(self, *extra, version="1.2.3", host=None,
                extension_id=EXTENSION_ID):
        args = [ROOT / "native" / "install.ps1",
                "-InstallDir", self.install_dir,
                "-PayloadDir", self.payload,
                "-Version", version,
                "-RegistryRoot", self.reg_root]
        if host:
            args += ["-HostName", host, "-ExtensionId", extension_id]
        args += [str(arg) for arg in extra]
        result = run_powershell(*args[1:], script=args[0], env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def uninstall(self, *extra):
        args = [ROOT / "native" / "uninstall.ps1",
                "-RegistryRoot", self.reg_root]
        args += [str(arg) for arg in extra]
        result = run_powershell(*args[1:], script=args[0], env=self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def reg_value(self, name, subkey=None):
        path = self.reg_path if subkey is None else subkey
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, name)

    # -- tests -----------------------------------------------------------
    def test_install_layout_manifest_and_registry(self):
        self.install(host=HOST)
        exe = self.install_dir / "MyDM.exe"
        self.assertTrue(exe.is_file())
        self.assertTrue((self.install_dir / "MyDMDetachedUpdater.exe").is_file())
        self.assertTrue((self.install_dir / "extension" / "manifest.json").is_file())
        self.assertTrue((self.install_dir / "firefox_extension" / "manifest.json").is_file())
        identity = json.loads((self.install_dir / "mydm-install.json").read_text(
            encoding="utf-8"))
        self.assertEqual(identity,
                         {"product": "MyDM", "version": "1.2.3", "channel": "beta"})
        updater_copy = (self.localappdata / "MyDM" / "updater" /
                        "MyDMDetachedUpdater.exe")
        self.assertEqual(updater_copy.read_bytes(), b"updater payload")

        manifest_path = self.appdata / "MyDM" / (HOST + ".json")
        raw = manifest_path.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "manifest has a UTF-8 BOM")
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["name"], HOST)
        self.assertEqual(data["type"], "stdio")
        self.assertEqual(data["allowed_origins"],
                         ["chrome-extension://" + EXTENSION_ID + "/"])
        self.assertEqual(data["path"], str(exe))

        expected = {
            "DisplayName": "MyDM Beta (Native)",
            "DisplayVersion": "1.2.3",
            "Publisher": "MyDM",
            "InstallLocation": str(self.install_dir),
            "DisplayIcon": str(exe),
        }
        for name, value in expected.items():
            self.assertEqual(self.reg_value(name)[0], value, name)
        self.assertIn("uninstall.ps1", self.reg_value("UninstallString")[0])
        number, kind = self.reg_value("NoModify")
        self.assertEqual(number, 1)
        self.assertEqual(kind, winreg.REG_DWORD)

        for browser in ("Google\\Chrome", "Microsoft\\Edge", "Mozilla"):
            path = "Software\\" + browser + "\\NativeMessagingHosts\\" + HOST
            self.assertEqual(self.reg_value("", path)[0], str(manifest_path))

        self.assertTrue((self.home / "Desktop" / "MyDM.lnk").is_file())
        start_menu = (self.appdata / "Microsoft" / "Windows" / "Start Menu" /
                      "Programs" / "MyDM")
        self.assertTrue((start_menu / "MyDM.lnk").is_file())
        self.assertTrue((start_menu / "Uninstall MyDM.lnk").is_file())

    def test_reinstall_creates_backup_and_is_idempotent(self):
        self.install()
        (self.install_dir / "sentinel.txt").write_text("v1", encoding="utf-8")
        self.install(version="1.2.4")
        backups = self.localappdata / "MyDM" / "backups"
        found = [path for path in backups.iterdir()
                 if path.is_dir() and path.name.startswith("installer-")]
        self.assertTrue(found, "no installer-<timestamp> backup was created")
        self.assertEqual((found[0] / "sentinel.txt").read_text(encoding="utf-8"), "v1")
        # Reinstalling again leaves a complete, usable layout.
        self.assertTrue((self.install_dir / "MyDM.exe").is_file())
        self.assertTrue((self.install_dir / "MyDMDetachedUpdater.exe").is_file())
        self.assertEqual(self.reg_value("DisplayVersion")[0], "1.2.4")

    def test_uninstall_preserves_user_data_and_full_removes_it(self):
        self.install("-Startup", host=HOST)
        config = self.appdata / "MyDM" / "config.json"
        config.write_text("{}", encoding="utf-8")
        database = self.localappdata / "MyDM" / "native-preview.sqlite3"
        database.write_bytes(b"native jobs")
        manifest_path = self.appdata / "MyDM" / (HOST + ".json")
        self.assertTrue(manifest_path.is_file())

        self.uninstall()
        self.assertFalse(self.install_dir.exists())
        self.assertFalse(manifest_path.exists())
        self.assertFalse((self.home / "Desktop" / "MyDM.lnk").exists())
        self.assertTrue(config.is_file(), "default uninstall deleted user config")
        self.assertTrue(database.is_file(), "default uninstall deleted the native DB")
        with self.assertRaises(OSError):
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.reg_path)
        for browser in ("Google\\Chrome", "Microsoft\\Edge", "Mozilla"):
            path = "Software\\" + browser + "\\NativeMessagingHosts\\" + HOST
            with self.assertRaises(OSError):
                winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)

        # Reinstall, then -Full must remove the preserved user data.
        self.install(host=HOST)
        self.assertTrue(self.install_dir.is_dir())
        self.uninstall("-Full")
        self.assertFalse(config.exists())
        self.assertFalse(database.exists())


if __name__ == "__main__":
    unittest.main()
