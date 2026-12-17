"""Build a self-contained MyDM beta release and update manifest.

Run this on the build machine (Python required).  The target machine receives
only the generated EXEs/ZIP and needs no Python installation.

Example:
    python tools/build_release.py --version 1.0.1 --set-version \
        --notes "Fixed pause timing."
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_FILE = os.path.join(ROOT, "app", "version.py")
BUILD_DIR = os.path.join(ROOT, "build")
DIST_DIR = os.path.join(ROOT, "dist")
LOCAL_DATA = os.environ.get(
    "LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
DEFAULT_RELEASES = os.path.join(LOCAL_DATA, "MyDM", "releases")


def run(arguments: list[str]) -> None:
    print("+", " ".join(arguments), flush=True)
    completed = subprocess.run(arguments, cwd=ROOT, check=False)
    if completed.returncode:
        raise SystemExit(f"Command failed with exit code {completed.returncode}: "
                         f"{arguments[0]}")


def current_version() -> tuple[str, str]:
    with open(VERSION_FILE, encoding="utf-8") as source:
        text = source.read()
    version = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    channel = re.search(r'^CHANNEL\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return (version.group(1) if version else ""), (channel.group(1) if channel else "")


def set_version(version: str, channel: str) -> None:
    with open(VERSION_FILE, encoding="utf-8") as source:
        text = source.read()
    text = re.sub(r'^APP_VERSION\s*=\s*"[^"]*"',
                  f'APP_VERSION = "{version}"', text, flags=re.MULTILINE)
    text = re.sub(r'^CHANNEL\s*=\s*"[^"]*"',
                  f'CHANNEL = "{channel}"', text, flags=re.MULTILINE)
    with open(VERSION_FILE, "w", encoding="utf-8") as output:
        output.write(text)


def version_tuple(version: str) -> tuple[int, int, int, int]:
    pieces = [int(part) if part.isdigit() else 0 for part in version.split(".")[:3]]
    while len(pieces) < 3:
        pieces.append(0)
    return (*pieces, 0)


def write_version_info(version: str, channel: str) -> str:
    os.makedirs(BUILD_DIR, exist_ok=True)
    path = os.path.join(BUILD_DIR, "version_info.txt")
    numbers = version_tuple(version)
    description = f"MyDM {channel} beta"
    content = f'''# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={numbers},
    prodvers={numbers},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('040904b0', [
        StringStruct('CompanyName', 'MyDM'),
        StringStruct('FileDescription', '{description}'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'MyDM'),
        StringStruct('LegalCopyright', ''),
        StringStruct('OriginalFilename', 'MyDM.exe'),
        StringStruct('ProductName', 'MyDM'),
        StringStruct('ProductVersion', '{version}'),
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
'''
    with open(path, "w", encoding="utf-8") as output:
        output.write(content)
    return path


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def zip_tree(source: str, destination: str) -> None:
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for folder, _dirs, files in os.walk(source):
            for name in sorted(files):
                full = os.path.join(folder, name)
                archive.write(full, os.path.relpath(full, source))


def write_json_atomic(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as output:
        json.dump(payload, output, indent=2)
        output.write("\n")
    os.replace(temporary, path)


def prune_packages(folder: str, keep: int = 3) -> None:
    packages = [os.path.join(folder, name) for name in os.listdir(folder)
                if name.startswith("MyDM-") and name.endswith(".zip")]
    packages.sort(key=os.path.getmtime, reverse=True)
    for path in packages[keep:]:
        os.remove(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--channel", default=None)
    parser.add_argument("--set-version", action="store_true",
                        help="write --version/--channel into app/version.py")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--notes", default="")
    parser.add_argument("--out", default=DEFAULT_RELEASES)
    args = parser.parse_args()

    source_version, source_channel = current_version()
    channel = args.channel or source_channel or "beta"
    if args.set_version:
        set_version(args.version, channel)
        source_version, channel = current_version()
    if source_version != args.version:
        raise SystemExit(
            f"app/version.py is {source_version}, requested {args.version}. "
            "Bump it or pass --set-version.")

    if not args.skip_tests:
        run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"])

    write_version_info(args.version, channel)
    run([sys.executable, "-m", "PyInstaller", "MyDM.spec",
         "--noconfirm", "--clean"])
    run([sys.executable, "-m", "PyInstaller", "MyDMHost.spec",
         "--noconfirm", "--clean"])
    run([sys.executable, "-m", "PyInstaller", "MyDMUpdater.spec",
         "--noconfirm", "--clean"])
    run([sys.executable, "-m", "PyInstaller", "MyDMUninstall.spec",
         "--noconfirm", "--clean"])

    gui_dir = os.path.join(DIST_DIR, "MyDM")
    host_exe = os.path.join(DIST_DIR, "MyDMHost.exe")
    updater_exe = os.path.join(DIST_DIR, "MyDMUpdater.exe")
    uninstaller_exe = os.path.join(DIST_DIR, "MyDMUninstall.exe")
    if not os.path.isfile(os.path.join(gui_dir, "MyDM.exe")):
        raise SystemExit("GUI build did not produce dist/MyDM/MyDM.exe")
    if not all(os.path.isfile(path) for path in
               (host_exe, updater_exe, uninstaller_exe)):
        raise SystemExit("Host, updater or uninstaller build did not produce an EXE.")

    # Bundle the updater in the app for discoverability, but copy it outside
    # the install directory immediately before a swap so Windows can rename it.
    shutil.copy2(host_exe, os.path.join(gui_dir, "MyDMHost.exe"))
    shutil.copy2(updater_exe, os.path.join(gui_dir, "MyDMUpdater.exe"))
    # Ship both browser integrations alongside the app so an update carries
    # the matching capture UI, not only the frozen desktop executables.
    for extension_dir in ("extension", "firefox_extension"):
        shutil.copytree(os.path.join(ROOT, extension_dir),
                        os.path.join(gui_dir, extension_dir), dirs_exist_ok=True)
    install_record = {"product": "MyDM", "version": args.version, "channel": channel}
    with open(os.path.join(gui_dir, "mydm-install.json"), "w", encoding="utf-8") as output:
        json.dump(install_record, output, indent=2)

    package_name = f"MyDM-{args.version}.zip"
    package_path = os.path.join(args.out, package_name)
    zip_tree(gui_dir, package_path)

    tools_dir = os.path.join(args.out, "tools")
    os.makedirs(tools_dir, exist_ok=True)
    shutil.copy2(updater_exe, os.path.join(tools_dir, "MyDMUpdater.exe"))
    shutil.copy2(uninstaller_exe, os.path.join(tools_dir, "MyDMUninstall.exe"))
    shutil.copy2(host_exe, os.path.join(tools_dir, "MyDMHost.exe"))

    notes = args.notes
    notes_path = os.path.join(args.out, f"notes-{args.version}.txt")
    if not notes and os.path.isfile(notes_path):
        with open(notes_path, encoding="utf-8") as source:
            notes = source.read().strip()

    import datetime
    manifest = {
        "schema": 1,
        "channel": channel,
        "version": args.version,
        "published": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "package": package_name,
        "sha256": sha256(package_path),
        "size": os.path.getsize(package_path),
        "min_version": "0.0.0",
        "notes": notes,
    }
    write_json_atomic(os.path.join(args.out, "latest.json"), manifest)
    prune_packages(args.out)

    print(f"\nRelease {args.version} ({channel}) written to {args.out}")
    print(f"  package: {package_path}")
    print(f"  updater: {os.path.join(tools_dir, 'MyDMUpdater.exe')}")
    print(f"  manifest: {os.path.join(args.out, 'latest.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
