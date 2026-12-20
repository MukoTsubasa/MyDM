"""The release folder is an ordered history; builds must take the next patch."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HELPER = ROOT / "native" / "release_version.ps1"


@unittest.skipUnless(shutil.which("powershell"),
                     "Windows PowerShell is required")
class NextReleaseVersionTests(unittest.TestCase):
    def next_version(self, names):
        with tempfile.TemporaryDirectory() as folder:
            for name in names:
                (pathlib.Path(folder) / name).write_text("stub")
            quoted = folder.replace("'", "''")
            script = (". '%s'; Get-NextReleaseVersion -Directory '%s'"
                      % (HELPER, quoted))
            result = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-Command", script],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

    def test_empty_folder_uses_fallback(self):
        self.assertEqual(self.next_version([]), "1.0.2")

    def test_takes_the_patch_after_the_highest_installer(self):
        self.assertEqual(self.next_version([
            "MyDMNative-Setup-1.0.2.exe",
            "MyDMNative-Setup-1.0.9.exe",
            "MyDMNative-Setup-1.0.14.exe",
        ]), "1.0.15")

    def test_ignores_unrelated_and_malformed_names(self):
        self.assertEqual(self.next_version([
            "MyDMNative-Setup-1.0.4.pdb",
            "MyDMNative-Setup-latest.exe",
            "MyDMNative-1.0.30.zip",
            "MyDMNative-Setup-1.0.7.exe",
        ]), "1.0.8")


if __name__ == "__main__":
    unittest.main()
