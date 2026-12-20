"""Real packaged wizard/CLI tests; no writes to production browser or Apps keys."""
import base64
import ctypes
from ctypes import wintypes as W
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
import zipfile

if os.name == "nt":
    import winreg
    from tests import native_identity

ROOT = Path(__file__).resolve().parents[1]
# Wizard execution tests must use the clearly named asInvoker test build.
# The production setup/uninstall wizards requireAdministrator and must never
# be launched from this test environment.
TEST_SETUP = ROOT / "native/out/test/MyDMNative-TestSetup-1.0.2.exe"
PRODUCTION_SETUP = ROOT / "native/out/release/MyDMNative-Setup-1.0.2.exe"
SETUP = Path(os.getenv("MYDM_SETUP_EXE") or TEST_SETUP)


def setup_version(path):
    """Version of the setup under test, from its file name (...-TestSetup-1.0.4.exe)."""
    match = re.search(r"(\d+\.\d+\.\d+)", Path(path).name)
    if not match:
        raise RuntimeError(f"Cannot determine setup version from {Path(path).name}")
    return match.group(1)


VERSION = setup_version(SETUP)


def refuse_elevated(path):
    """Never launch a wizard whose embedded manifest asks for elevation."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return
    if b"requireAdministrator" in data:
        raise unittest.SkipTest(f"Refusing to launch elevated executable: {path}")
APPS = r"HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBeta"
RUN = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
HOST = "com.mydm.host"
NAME = "MyDM"


def remove_test_key(path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            while winreg.QueryInfoKey(key)[0]:
                remove_test_key(path + "\\" + winreg.EnumKey(key, 0))
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except FileNotFoundError:
        pass


@unittest.skipUnless(os.name == "nt" and SETUP.is_file(), "Build native setup first")
class NativeInstallerTests(unittest.TestCase):
    def setUp(self):
        refuse_elevated(SETUP)
        if "test" not in SETUP.name.lower():
            raise unittest.SkipTest(f"Only the clearly named test setup may run: {SETUP.name}")
        tmp = tempfile.TemporaryDirectory(prefix="MyDM beta test ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Temp").mkdir()
        token = uuid.uuid4().hex
        self.prefix = "Software\\MyDMSetupTests\\" + token + "\\"
        (self.root / ".mydm-sandbox").write_text(token, encoding="utf-8")
        self.addCleanup(remove_test_key, self.prefix.rstrip("\\"))
        self.env = dict(os.environ, MYDM_SETUP_TEST_ID=token, MYDM_SETUP_TEST_ROOT=tmp.name,
                        LOCALAPPDATA=str(self.root / "Local"), APPDATA=str(self.root / "Roaming"),
                        USERPROFILE=str(self.root / "User"), TEMP=tmp.name, TMP=tmp.name)
        self.dest = self.root / "ProgramFiles/MyDM"
        self.desktop = self.root / "User/Desktop/MyDM.lnk"
        self.menu = self.root / "ProgramData/Microsoft/Windows/Start Menu/Programs/MyDM"
        self.tools = self.root / "Local/MyDM/uninstaller"
        self.helper = self.tools / "MyDMUninstall.exe"
        self.manifest = self.root / "Roaming/MyDM" / (HOST + ".json")
        self.db = self.root / "Local/MyDM/native-preview.sqlite3"
        self.legacy = [self.root / "Roaming/MyDM/downloads.sqlite3",
                       self.root / "Roaming/MyDM/legacy-host.json",
                       self.root / "Local/MyDM/legacy-uninstaller.exe",
                       self.root / "User/Downloads/unfinished.part",
                       self.root / "User/Desktop/MyDM-Old.lnk"]
        for file in self.legacy + [self.db]:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"preserve me")

    def value(self, key, name=""):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.prefix + key) as handle:
            return winreg.QueryValueEx(handle, name)[0]

    def invoke(self, *args, success=True):
        refuse_elevated(args[0])
        result = subprocess.run(args, cwd=self.root, env=self.env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)

    def install(self, *args, success=True):
        self.invoke(SETUP, "--install-dir", self.dest, "--no-launch", *args, success=success)

    def test_layout_host_and_uninstall(self):
        self.install("--startup")
        for name in ["MyDM.exe", "MyDMHost.exe", "MyDMUpdater.exe", "MyDMUninstall.exe"]:
            self.assertTrue((self.dest / name).read_bytes().startswith(b"MZ"))
        self.assertEqual((self.root / "Local/MyDM/updater/MyDMUpdater.exe").read_bytes(),
                         (self.dest / "MyDMUpdater.exe").read_bytes())
        self.assertEqual({path.name for path in self.dest.iterdir()},
                         {"MyDM.exe", "MyDMHost.exe", "MyDMUpdater.exe",
                          "MyDMUninstall.exe", "extension", "firefox_extension"})
        with zipfile.ZipFile(SETUP.parent / f"MyDMNative-{VERSION}.zip") as archive:
            tops = {name.split("/")[0] for name in archive.namelist()}
            self.assertEqual(tops, {"MyDM.exe", "MyDMHost.exe", "MyDMUpdater.exe",
                                    "MyDMUninstall.exe", "extension", "firefox_extension"})
            self.assertNotIn("mydm-install.json", archive.namelist())
        self.assertEqual(self.value(APPS, "InstallLocation"), str(self.dest))
        self.assertEqual(self.value(APPS, "UninstallString"), f'"{self.helper}"')
        self.assertEqual(self.value(RUN, NAME), f'"{self.dest / "MyDM.exe"}"')
        self.assertTrue(self.desktop.is_file())
        self.assertEqual(len(list(self.menu.glob("*.lnk"))), 2)
        self.assertTrue((self.menu / "Uninstall MyDM.lnk").is_file())
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertEqual(data["path"], str(self.dest / "MyDMHost.exe"))
        chrome = json.loads((self.dest / "extension/manifest.json").read_bytes())
        digest = hashlib.sha256(base64.b64decode(chrome["key"])).hexdigest()[:32]
        extension = "".join(chr(97 + int(x, 16)) for x in digest)
        self.assertNotIn("mydm_extension_id", chrome)
        identity = native_identity.read(self.dest / "MyDM.exe")
        self.assertEqual(identity["extension_id"], extension)
        self.assertIn(f"chrome-extension://{extension}/", data["allowed_origins"])
        self.assertIn("chrome-extension://nihibmlkjbinhokgdnchoennmdihbije/", data["allowed_origins"])
        firefox = json.loads((self.dest / "firefox_extension/manifest.json").read_bytes())
        self.assertEqual(firefox["applications"]["gecko"]["id"], "mydm@example.com")
        self.assertEqual(data["allowed_extensions"], ["mydm@example.com"])
        keys = [f"HKCU\\Software\\{vendor}\\NativeMessagingHosts\\{HOST}"
                for vendor in (r"Google\Chrome", r"Microsoft\Edge", "Mozilla")]
        for key in keys:
            self.assertEqual(self.value(key), str(self.manifest))
        self.invoke(self.helper, "--yes")
        for path in (self.dest, self.helper, self.desktop, self.menu, self.manifest):
            self.assertFalse(path.exists(), str(path))
        for key in keys + [APPS]:
            with self.assertRaises(FileNotFoundError):
                self.value(key)
        with self.assertRaises(FileNotFoundError):
            self.value(RUN, NAME)
        for file in self.legacy + [self.db]:
            self.assertEqual(file.read_bytes(), b"preserve me")

    def test_overwrite_upgrade_backup_and_full_uninstall(self):
        self.install()
        self.install(success=False)
        native_identity.stamp(self.dest / "MyDM.exe", native_identity.identity("1.0.0"))
        self.install()
        backups = self.root / "Local/MyDM/backups"
        olds = [path for path in backups.glob("installer-*/app/MyDM.exe")
                if (native_identity.read(path) or {}).get("version") == "1.0.0"]
        self.assertTrue(olds, "the 1.0.0 build was not backed up")
        self.install("--replace", "--no-host", "--no-start-menu", "--no-shortcut")
        # Python semantics: unchecked options skip creation and keep owned items.
        self.assertTrue(self.manifest.exists())
        self.assertTrue(self.desktop.exists())
        self.assertEqual(len(list(self.menu.glob("*.lnk"))), 2)
        extra = self.dest / "user-file.part"
        extra.write_bytes(b"user")
        self.invoke(self.helper, "--yes", "--full")
        self.assertFalse(self.db.exists())
        self.assertFalse(self.manifest.exists())
        self.assertFalse(self.desktop.exists())
        self.assertFalse(list(self.menu.glob("*.lnk")))
        self.assertEqual(extra.read_bytes(), b"user")
        for path in self.legacy:
            self.assertEqual(path.read_bytes(), b"preserve me")

    def test_reject_unowned_destination_and_rollback_failed_repair(self):
        self.dest.mkdir(parents=True)
        sentinel = self.dest / "MyDM.exe"
        sentinel.write_bytes(b"unrelated")
        self.install("--replace", success=False)
        self.assertEqual(sentinel.read_bytes(), b"unrelated")
        sentinel.unlink()
        self.install()
        original = (self.dest / "MyDM.exe").read_bytes()
        sentinel.write_bytes(original + b"rollback-sentinel")
        previous = self.manifest.read_bytes()
        result = subprocess.run(
            [SETUP, "--install-dir", self.dest, "--no-launch", "--replace", "--extension-id", "bad"],
            cwd=self.root, env=self.env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"Invalid Chromium extension ID", result.stderr)
        saved = [path for path in
                 (self.root / "Local/MyDM/backups").glob("installer-*/app/MyDM.exe")
                 if path.read_bytes().endswith(b"rollback-sentinel")]
        self.assertTrue(saved, "pre-failure backup was not created")
        self.assertEqual(sentinel.read_bytes(), original + b"rollback-sentinel")
        self.assertEqual(self.manifest.read_bytes(), previous)
        self.invoke(SETUP, "--install-dir", self.root / "other", "--no-launch", success=False)
        self.assertFalse((self.root / "other").exists())
        native_identity.stamp(sentinel, None)
        unmarked = sentinel.read_bytes()
        self.invoke(self.helper, "--yes", success=False)
        self.assertEqual(sentinel.read_bytes(), unmarked)

    def test_owned_process_path_matching(self):
        # The test build never terminates processes; it only matches paths.
        for install_dir, executable, expected in [
                (self.dest, self.dest / "MyDM.exe", True),
                (self.dest, self.dest / "MyDMHost.exe", True),
                (self.dest, self.dest / "mydm.EXE", True),
                (self.dest, self.dest / "Other.exe", False),
                (self.dest, self.dest / "nested/MyDM.exe", False),
                (self.dest, self.root / "ProgramFiles/Other/MyDM.exe", False)]:
            result = subprocess.run(
                [SETUP, "--test-owned-process", install_dir, executable],
                cwd=self.root, env=self.env, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0 if expected else 1,
                             (install_dir, executable, result.stderr))

    def test_python_shaped_registration_is_detected_but_not_uninstalled(self):
        python_dir = self.root / "PythonMyDM"
        python_dir.mkdir()
        self.install()  # obtain a real MyDM.exe binary
        for name in ("MyDM.exe", "MyDMHost.exe"):
            shutil.copy2(self.dest / name, python_dir / name)
        shutil.copy2(self.dest / "MyDMUpdater.exe", python_dir / "MyDMUpdater.exe")
        native_identity.stamp(python_dir / "MyDM.exe", None)
        (python_dir / "mydm-install.json").write_text(
            json.dumps({"product": "MyDM", "version": "1.0.0", "channel": "beta"}))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.prefix + APPS) as key:
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(python_dir))
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0.0")
        self.invoke(self.helper, "--yes", success=False)
        self.assertTrue((python_dir / "MyDM.exe").is_file())
        # Legacy consent: no replacement without an explicit overwrite.
        self.invoke(SETUP, "--install-dir", python_dir, "--no-launch",
                    "--no-host", "--no-shortcut", "--no-start-menu", success=False)
        self.assertIsNone(native_identity.read(python_dir / "MyDM.exe"))
        self.invoke(SETUP, "--install-dir", python_dir, "--replace", "--no-launch",
                    "--no-host", "--no-shortcut", "--no-start-menu")
        self.assertFalse((python_dir / "mydm-install.json").exists())
        self.assertEqual(native_identity.read(python_dir / "MyDM.exe")["version"], VERSION)

    def test_markerless_registered_and_whole_tree_backup(self):
        self.install()
        nested = self.dest / "nested/legacy.dat"
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"legacy")
        self.install("--replace")
        saved = next((self.root / "Local/MyDM/backups").glob("installer-*/tree/nested/legacy.dat"))
        self.assertEqual(saved.read_bytes(), b"legacy")
        self.assertEqual(nested.read_bytes(), b"legacy")
        markerless = self.root / "MarkerlessMyDM"
        markerless.mkdir()
        for name in ("MyDM.exe", "MyDMHost.exe"):
            shutil.copy2(self.dest / name, markerless / name)
        native_identity.stamp(markerless / "MyDM.exe", None)
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(json.dumps(
            {"name": HOST, "path": str(markerless / "MyDMHost.exe")}))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.prefix + APPS) as key:
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(markerless))
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0.0")
        self.invoke(SETUP, "--install-dir", markerless, "--replace", "--no-launch",
                    "--no-host", "--no-shortcut", "--no-start-menu")
        self.assertEqual(native_identity.read(markerless / "MyDM.exe")["version"], VERSION)

    def test_foreign_host_registration_is_preserved(self):
        self.install()
        foreign = {"name": HOST, "path": str(self.root / "Elsewhere/MyDMHost.exe")}
        self.manifest.write_text(json.dumps(foreign))
        self.invoke(self.helper, "--yes")
        self.assertEqual(json.loads(self.manifest.read_text()), foreign)
        key = f"HKCU\\Software\\Google\\Chrome\\NativeMessagingHosts\\{HOST}"
        self.assertEqual(self.value(key), str(self.manifest))
        self.assertFalse(self.dest.exists())

    def test_markerless_and_dummy_installs_are_refused(self):
        self.install()
        markerless = self.root / "MarkerlessMyDM"
        markerless.mkdir()
        for name in ("MyDM.exe", "MyDMHost.exe"):
            shutil.copy2(self.dest / name, markerless / name)
        native_identity.stamp(markerless / "MyDM.exe", None)
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(json.dumps(
            {"name": HOST, "path": str(markerless / "MyDMHost.exe")}))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.prefix + APPS) as key:
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(markerless))
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0.0")
        self.invoke(self.helper, "--yes", success=False)
        self.assertTrue((markerless / "MyDM.exe").is_file())
        dummy = self.root / "DummyMyDM"
        dummy.mkdir()
        (dummy / "mydm-install.json").write_text(
            json.dumps({"product": "MyDM", "version": "1.0.0", "channel": "beta"}))
        (dummy / "MyDM.exe").write_bytes(b"not a pe")
        (dummy / "MyDMHost.exe").write_bytes(b"not a pe")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.prefix + APPS) as key:
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(dummy))
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0.0")
        self.invoke(SETUP, "--install-dir", dummy, "--replace", "--no-launch",
                    "--no-host", "--no-shortcut", "--no-start-menu", success=False)
        self.assertEqual((dummy / "MyDM.exe").read_bytes(), b"not a pe")

    def test_existing_pe_identity_upgrade(self):
        self.install()
        fixture = self.root / "Existing100"
        shutil.copytree(self.dest, fixture)
        native_identity.stamp(fixture / "MyDM.exe", native_identity.identity("1.0.0"))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.prefix + APPS) as key:
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(fixture))
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "1.0.0")
        self.invoke(SETUP, "--install-dir", fixture, "--no-launch",
                    "--no-host", "--no-shortcut", "--no-start-menu")
        self.assertEqual(native_identity.read(fixture / "MyDM.exe")["version"], VERSION)
        self.assertFalse((fixture / "mydm-install.json").exists())

    def test_tampered_external_helper_is_refused(self):
        self.install()
        external = self.root / "Local/MyDM/uninstaller/MyDMUninstall.exe"
        external.write_bytes(external.read_bytes() + b"tampered")
        result = subprocess.run([self.dest / "MyDMUninstall.exe", "--yes"],
                                cwd=self.root, env=self.env,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue((self.dest / "MyDM.exe").is_file())

    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_packaged_worker_to_launcher(self):
        self.install()
        self.db.unlink()
        self.invoke("node", ROOT / "tests/native_extension_bridge.js", self.dest / "MyDMHost.exe",
                    self.dest / "extension/background.js", "preview")

    def test_gui_install_finish_and_uninstall(self):
        user = ctypes.WinDLL("user32")
        user.FindWindowExW.argtypes = W.HWND, W.HWND, W.LPCWSTR, W.LPCWSTR
        user.FindWindowExW.restype = W.HWND
        user.GetDlgItem.argtypes = W.HWND, ctypes.c_int
        user.GetDlgItem.restype = W.HWND
        user.PostMessageW.argtypes = W.HWND, W.UINT, W.WPARAM, W.LPARAM
        user.SendMessageW.argtypes = user.PostMessageW.argtypes
        user.GetClientRect.argtypes = W.HWND, ctypes.POINTER(W.RECT)
        user.GetClientRect.restype = W.BOOL

        def wait_for(check):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                value = check()
                if value:
                    return value
                time.sleep(.05)
            self.fail("Wizard did not reach expected state")

        def owned(pid, exclude=None):
            window = None
            while (window := user.FindWindowExW(None, window, "#32770", None)):
                owner = W.DWORD()
                user.GetWindowThreadProcessId(W.HWND(window), ctypes.byref(owner))
                if (owner.value == pid and window != exclude and
                        user.IsWindowVisible(W.HWND(window))):
                    return window

        def text(hwnd):
            value = ctypes.create_unicode_buffer(512)
            # GetWindowTextW cannot read another process's edit control.
            user.SendMessageW(hwnd, 0x000D, len(value), ctypes.addressof(value))
            return value.value

        for removing in [False, True]:
            with subprocess.Popen([self.helper if removing else SETUP], cwd=self.root, env=self.env) as p:
                try:
                    dialog = wait_for(lambda: owned(p.pid))
                    item = lambda i: user.GetDlgItem(dialog, i)
                    wait_for(lambda: item(108) and user.SendMessageW(item(108), 0xF0, 0, 0))
                    if not removing:
                        self.assertEqual(text(item(103)), str(self.dest))
                        self.assertEqual([user.SendMessageW(item(i), 0xF0, 0, 0)
                                          for i in range(108, 113)], [1, 1, 1, 0, 1])
                        user.SendMessageW(item(112), 0xF1, 0, 0)
                    user.PostMessageW(dialog, 0x111, 1, 0)
                    prompt = wait_for(lambda: owned(p.pid, dialog))
                    button = wait_for(lambda: user.FindWindowExW(prompt, None, "Button", None))
                    message = ""
                    child = None
                    while (child := user.FindWindowExW(prompt, child, "Static", None)):
                        message += text(child)
                    self.assertIn("uninstalled" if removing else "installed successfully", message,
                                  (message, text(item(114))))
                    if not removing:
                        client = W.RECT()
                        self.assertTrue(user.GetClientRect(W.HWND(dialog), ctypes.byref(client)))
                        size = (client.right - client.left, client.bottom - client.top)
                        # setup_main.cpp documents the Python reference client
                        # sizes as minimums; content measurement may grow them.
                        self.assertGreaterEqual(size[0], 374)
                        self.assertGreaterEqual(size[1], 152)
                        # No visible child may be clipped, as in GuiLayoutTests.
                        user.GetWindow.argtypes = W.HWND, W.UINT
                        user.GetWindow.restype = W.HWND
                        user.GetWindowRect.argtypes = W.HWND, ctypes.POINTER(W.RECT)
                        user.GetWindowRect.restype = W.BOOL
                        user.MapWindowPoints.argtypes = (W.HWND, W.HWND,
                                                         ctypes.POINTER(W.POINT), W.UINT)
                        user.MapWindowPoints.restype = ctypes.c_int
                        user.IsWindowVisible.argtypes = W.HWND,
                        user.IsWindowVisible.restype = W.BOOL
                        checked = 0
                        child = user.GetWindow(W.HWND(dialog), 5)  # GW_CHILD
                        while child:
                            if user.IsWindowVisible(child):
                                rect = W.RECT()
                                self.assertTrue(user.GetWindowRect(child, ctypes.byref(rect)))
                                points = (W.POINT * 2)((rect.left, rect.top),
                                                      (rect.right, rect.bottom))
                                user.MapWindowPoints(None, W.HWND(dialog), points, 2)
                                self.assertGreaterEqual(points[0].x, -2)
                                self.assertGreaterEqual(points[0].y, -2)
                                self.assertLessEqual(points[1].x, size[0] + 2)
                                self.assertLessEqual(points[1].y, size[1] + 2)
                                checked += 1
                            child = user.GetWindow(child, 2)  # GW_HWNDNEXT
                        self.assertGreater(checked, 3)
                    user.PostMessageW(button, 0xF5, 0, 0)
                    if not removing:
                        wait_for(lambda: text(item(1)) == "Finish")
                        self.assertTrue(self.helper.is_file())
                        user.PostMessageW(dialog, 0x111, 1, 0)
                    self.assertEqual(p.wait(timeout=10), 0)
                finally:
                    if p.poll() is None:
                        p.kill()
        self.assertFalse(self.dest.exists())
        self.assertTrue(self.db.exists())


class ManifestTests(unittest.TestCase):
    """Executable manifests are data: inspect them without launching anything."""

    ASM3 = "{urn:schemas-microsoft-com:asm.v3}"
    SETTINGS = "{http://schemas.microsoft.com/SMI/2016/WindowsSettings}"

    def read_manifest(self, name):
        import xml.etree.ElementTree as ET
        return ET.fromstring((ROOT / "native" / name).read_bytes())

    def test_production_wizards_require_administrator(self):
        for name, expected in (("setup.manifest", "requireAdministrator"),
                               ("setup_test.manifest", "asInvoker")):
            root = self.read_manifest(name)
            level = root.find(f".//{self.ASM3}requestedExecutionLevel")
            self.assertIsNotNone(level, name)
            self.assertEqual(level.get("level"), expected, name)
            self.assertFalse(level.get("uiAccess") == "true", name)
            settings = root.find(f".//{self.ASM3}windowsSettings")
            self.assertIn("PerMonitorV2", settings.find(self.SETTINGS + "dpiAwareness").text, name)
            self.assertEqual(settings.find(self.SETTINGS + "longPathAware").text, "true", name)
        app = self.read_manifest("app.manifest")
        self.assertIsNone(app.find(f".//{self.ASM3}requestedExecutionLevel"),
                          "ordinary MyDM and host binaries must stay non-elevated")

    def test_embedded_manifests_match_build_kind(self):
        if not SETUP.is_file():
            self.skipTest("Build native setup first")
        data = SETUP.read_bytes()
        self.assertIn(b'level="asInvoker"', data)
        self.assertNotIn(b'level="requireAdministrator"', data)
        self.assertIn(b"longPathAware", data)
        self.assertIn(b"PerMonitorV2", data)
        if PRODUCTION_SETUP.is_file():
            self.assertIn(b'level="requireAdministrator"', PRODUCTION_SETUP.read_bytes())

    def test_refuses_elevated_setup_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "MyDMNative-Setup-1.0.2.exe"
            fake.write_bytes(b'MZ<requestedExecutionLevel level="requireAdministrator"/>')
            with self.assertRaises(unittest.SkipTest):
                refuse_elevated(fake)
            safe = Path(tmp) / "MyDMNative-TestSetup-1.0.2.exe"
            safe.write_bytes(b'MZ<requestedExecutionLevel level="asInvoker"/>')
            refuse_elevated(safe)


@unittest.skipUnless(os.name == "nt" and SETUP.is_file(), "Build native test setup first")
class GuiLayoutTests(unittest.TestCase):
    """Measure real dialog rectangles; only the asInvoker test wizards run."""

    def setUp(self):
        refuse_elevated(SETUP)
        tmp = tempfile.TemporaryDirectory(prefix="MyDM layout test ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "Temp").mkdir()
        token = uuid.uuid4().hex
        self.prefix = "Software\\MyDMSetupTests\\" + token + "\\"
        (self.root / ".mydm-sandbox").write_text(token, encoding="utf-8")
        self.addCleanup(remove_test_key, self.prefix.rstrip("\\"))
        self.env = dict(os.environ, MYDM_SETUP_TEST_ID=token, MYDM_SETUP_TEST_ROOT=tmp.name,
                        LOCALAPPDATA=str(self.root / "Local"), APPDATA=str(self.root / "Roaming"),
                        USERPROFILE=str(self.root / "User"), TEMP=tmp.name, TMP=tmp.name)
        self.dest = self.root / "ProgramFiles/MyDM"
        self.helper = self.root / "Local/MyDM/uninstaller/MyDMUninstall.exe"
        self.user = ctypes.WinDLL("user32")
        for name, args, result in (
                ("FindWindowExW", (W.HWND, W.HWND, W.LPCWSTR, W.LPCWSTR), W.HWND),
                ("GetDlgItem", (W.HWND, ctypes.c_int), W.HWND),
                ("GetClientRect", (W.HWND, ctypes.POINTER(W.RECT)), W.BOOL),
                ("GetWindowRect", (W.HWND, ctypes.POINTER(W.RECT)), W.BOOL),
                ("GetWindow", (W.HWND, W.UINT), W.HWND),
                ("IsWindowVisible", (W.HWND,), W.BOOL),
                ("IsWindowEnabled", (W.HWND,), W.BOOL),
                ("SendMessageW", (W.HWND, W.UINT, W.WPARAM, W.LPARAM), ctypes.c_ssize_t),
                ("PostMessageW", (W.HWND, W.UINT, W.WPARAM, W.LPARAM), W.BOOL),
                ("MapWindowPoints", (W.HWND, W.HWND, ctypes.POINTER(W.POINT), W.UINT), ctypes.c_int),
                ("GetWindowThreadProcessId", (W.HWND, ctypes.POINTER(W.DWORD)), W.DWORD),
                ("GetDpiForWindow", (W.HWND,), W.UINT)):
            fn = getattr(self.user, name)
            fn.argtypes = args
            fn.restype = result

    def owned(self, pid, exclude=None):
        window = None
        while (window := self.user.FindWindowExW(None, window, "#32770", None)):
            owner = W.DWORD()
            self.user.GetWindowThreadProcessId(W.HWND(window), ctypes.byref(owner))
            if (owner.value == pid and window != exclude and
                    self.user.IsWindowVisible(W.HWND(window))):
                return window

    def wait(self, check, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(.05)
        self.fail("wizard did not reach expected state")

    def text(self, hwnd):
        value = ctypes.create_unicode_buffer(512)
        self.user.SendMessageW(hwnd, 0x000D, len(value), ctypes.addressof(value))
        return value.value

    def measure(self, dialog):
        client = W.RECT()
        self.assertTrue(self.user.GetClientRect(W.HWND(dialog), ctypes.byref(client)))
        size = (client.right - client.left, client.bottom - client.top)
        self.assertGreaterEqual(size[0], 300)
        self.assertGreaterEqual(size[1], 140)
        checked = 0
        child = self.user.GetWindow(W.HWND(dialog), 5)  # GW_CHILD
        while child:
            if self.user.IsWindowVisible(child):
                rect = W.RECT()
                self.assertTrue(self.user.GetWindowRect(child, ctypes.byref(rect)))
                points = (W.POINT * 2)((rect.left, rect.top), (rect.right, rect.bottom))
                self.user.MapWindowPoints(None, W.HWND(dialog), points, 2)
                self.assertGreaterEqual(points[0].x, -2)
                self.assertGreaterEqual(points[0].y, -2)
                self.assertLessEqual(points[1].x, size[0] + 2)
                self.assertLessEqual(points[1].y, size[1] + 2)
                checked += 1
            child = self.user.GetWindow(child, 2)  # GW_HWNDNEXT
        self.assertGreater(checked, 3)
        print(f"measured client {size[0]}x{size[1]}")
        return size

    def test_measured_layouts_and_state_transitions(self):
        # New installation: compact page, Update row collapsed and disabled.
        with subprocess.Popen([SETUP], env=self.env) as p:
            try:
                dialog = self.wait(lambda: self.owned(p.pid))
                self.wait(lambda: self.user.GetDlgItem(W.HWND(dialog), 108))
                update = self.user.GetDlgItem(W.HWND(dialog), 106)
                self.assertEqual(self.user.IsWindowVisible(update), 0)
                self.assertEqual(self.user.IsWindowEnabled(update), 0)
                new_size = self.measure(dialog)
                self.user.PostMessageW(W.HWND(dialog), 0x111, 2, 0)  # IDCANCEL
                self.assertEqual(p.wait(timeout=10), 0)
            finally:
                if p.poll() is None:
                    p.kill()

        # An older registered installation shows the wider page and Update.
        subprocess.run([SETUP, "--install-dir", self.dest, "--no-launch"],
                       env=self.env, check=True, timeout=30)
        # Same version: Update is disabled and Overwrite is not preselected.
        with subprocess.Popen([SETUP], env=self.env) as p:
            try:
                dialog = self.wait(lambda: self.owned(p.pid))
                update = self.user.GetDlgItem(W.HWND(dialog), 106)
                self.wait(lambda: self.user.IsWindowVisible(update))
                self.assertEqual(self.user.IsWindowEnabled(update), 0)
                self.assertEqual(self.user.SendMessageW(
                    self.user.GetDlgItem(W.HWND(dialog), 107), 0xF0, 0, 0), 0)
                self.user.PostMessageW(W.HWND(dialog), 0x111, 2, 0)
                self.assertEqual(p.wait(timeout=10), 0)
            finally:
                if p.poll() is None:
                    p.kill()
        native_identity.stamp(self.dest / "MyDM.exe",
                              native_identity.identity("1.0.0"))
        with subprocess.Popen([SETUP], env=self.env) as p:
            try:
                dialog = self.wait(lambda: self.owned(p.pid))
                update = self.user.GetDlgItem(W.HWND(dialog), 106)
                self.wait(lambda: self.user.IsWindowVisible(update) and
                          self.user.IsWindowEnabled(update))
                self.assertEqual(self.user.SendMessageW(update, 0xF0, 0, 0), 1)
                self.assertEqual(self.user.SendMessageW(
                    self.user.GetDlgItem(W.HWND(dialog), 107), 0xF0, 0, 0), 0)
                existing_size = self.measure(dialog)
                scale = new_size[0] / 374
                self.assertAlmostEqual(existing_size[0], round(480 * scale), delta=16)
                self.assertAlmostEqual(existing_size[1], round(338 * scale), delta=16)
                self.assertGreater(existing_size[0], new_size[0])
                # Suppress the post-install launch before starting.
                self.user.SendMessageW(self.user.GetDlgItem(W.HWND(dialog), 112), 0xF1, 0, 0)
                self.user.PostMessageW(W.HWND(dialog), 0x111, 1, 0)  # IDOK / Install
                prompt = self.wait(lambda: self.owned(p.pid, exclude=dialog))
                button = self.wait(lambda: self.user.FindWindowExW(
                    W.HWND(prompt), None, "Button", None))
                self.user.PostMessageW(W.HWND(button), 0xF5, 0, 0)  # BM_CLICK
                finish = self.user.GetDlgItem(W.HWND(dialog), 1)
                self.wait(lambda: self.user.IsWindowVisible(finish) and
                          self.text(finish) == "Finish")
                finish_size = self.measure(dialog)
                self.assertNotEqual(finish_size, existing_size)
                self.user.PostMessageW(W.HWND(dialog), 0x111, 1, 0)
                self.assertEqual(p.wait(timeout=10), 0)
            finally:
                if p.poll() is None:
                    p.kill()

        # Uninstall page: retention is checked by default and everything fits.
        self.assertTrue(self.helper.is_file())
        refuse_elevated(self.helper)
        with subprocess.Popen([self.helper], env=self.env) as p:
            try:
                dialog = self.wait(lambda: self.owned(p.pid))
                keep = self.user.GetDlgItem(W.HWND(dialog), 108)
                self.wait(lambda: keep and self.user.IsWindowVisible(keep))
                self.assertEqual(self.user.SendMessageW(keep, 0xF0, 0, 0), 1)
                uninstall_size = self.measure(dialog)
                self.assertAlmostEqual(uninstall_size[0], round(442 * scale), delta=16)
                self.assertGreaterEqual(uninstall_size[1], round(258 * scale))
                self.user.PostMessageW(W.HWND(dialog), 0x111, 2, 0)
                self.assertEqual(p.wait(timeout=10), 0)
            finally:
                if p.poll() is None:
                    p.kill()
