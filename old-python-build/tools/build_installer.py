"""Build a single-file MyDM setup.exe from the latest local beta release.

Run on the build machine:
    python tools\build_installer.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_DATA = os.environ.get(
    "LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
RELEASES = os.path.join(LOCAL_DATA, "MyDM", "releases")
PAYLOAD = os.path.join(ROOT, "build", "installer_payload")
DIST = os.path.join(ROOT, "dist")


def main() -> int:
    manifest_path = os.path.join(RELEASES, "latest.json")
    if not os.path.isfile(manifest_path):
        raise SystemExit(f"No release manifest at {manifest_path}")
    with open(manifest_path, encoding="utf-8") as source:
        manifest = json.load(source)
    version = str(manifest["version"])
    package = os.path.join(RELEASES, str(manifest["package"]))
    updater = os.path.join(RELEASES, "tools", "MyDMUpdater.exe")
    uninstaller = os.path.join(RELEASES, "tools", "MyDMUninstall.exe")
    if not all(os.path.isfile(path) for path in (package, updater, uninstaller)):
        raise SystemExit("Release package, updater or uninstaller is missing; build a release first.")

    if os.path.isdir(PAYLOAD):
        shutil.rmtree(PAYLOAD)
    os.makedirs(PAYLOAD, exist_ok=True)
    shutil.copy2(package, os.path.join(PAYLOAD, os.path.basename(package)))
    shutil.copy2(updater, os.path.join(PAYLOAD, "MyDMUpdater.exe"))
    shutil.copy2(uninstaller, os.path.join(PAYLOAD, "MyDMUninstall.exe"))

    command = [sys.executable, "-m", "PyInstaller", "MyDMInstaller.spec",
               "--noconfirm", "--clean"]
    print("+", " ".join(command), flush=True)
    completed = subprocess.run(command, cwd=ROOT, check=False)
    if completed.returncode:
        return completed.returncode

    built = os.path.join(DIST, "MyDMInstaller.exe")
    destination = os.path.join(ROOT, f"MyDM-Setup-{version}.exe")
    shutil.copy2(built, destination)
    print(f"\nInstaller written to: {destination}")
    print(f"Size: {os.path.getsize(destination) / 1024 / 1024:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
