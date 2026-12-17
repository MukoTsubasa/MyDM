"""Self-contained MyDM beta updater.

This file is built with PyInstaller into MyDMUpdater.exe.  It never imports the
application and needs no Python on the target machine.  It waits for the old
process, verifies the staged package, backs up data, swaps the install folder,
restarts the app and rolls back if the new build fails to start.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile

LOCAL_DATA = os.environ.get(
    "LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
APP_DATA = os.path.join(
    os.environ.get("APPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Roaming")),
    "MyDM")
BASE_DIR = os.path.join(LOCAL_DATA, "MyDM")
UPDATES_DIR = os.path.join(BASE_DIR, "updates")
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")
LOCK_FILE = os.path.join(BASE_DIR, "updater.lock")
START_MARKER = os.path.join(APP_DATA, "last-start.json")
LOG_PATH = os.path.join(BASE_DIR, "update.log")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as output:
            output.write(line)
    except OSError:
        pass
    print(line, end="")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        except (AttributeError, OSError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_lock() -> bool:
    try:
        os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
        if os.path.isfile(LOCK_FILE):
            with open(LOCK_FILE, encoding="utf-8") as source:
                other = int(source.read().strip() or 0)
            if pid_alive(other):
                log(f"Another updater is already running (pid {other}).")
                return False
        with open(LOCK_FILE, "w", encoding="utf-8") as output:
            output.write(str(os.getpid()))
        return True
    except (OSError, ValueError):
        return False


def release_lock() -> None:
    try:
        os.remove(LOCK_FILE)
    except OSError:
        pass


def wait_for_pid(pid: int, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if pid_alive(pid):
        raise RuntimeError(f"MyDM process {pid} did not exit within {timeout:.0f}s.")


def stop_process(name: str) -> None:
    try:
        subprocess.run(["taskkill", "/F", "/IM", name],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=CREATE_NO_WINDOW, check=False)
    except OSError:
        pass


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_package(path: str, expected_hash: str | None,
                   expected_size: int | None) -> None:
    if not os.path.isfile(path):
        raise RuntimeError(f"Update package not found: {path}")
    size = os.path.getsize(path)
    if expected_size and size != expected_size:
        raise RuntimeError(f"Package size mismatch: expected {expected_size}, got {size}.")
    actual = sha256(path)
    if expected_hash and actual.lower() != expected_hash.lower():
        raise RuntimeError(f"Package SHA-256 mismatch: expected {expected_hash}, got {actual}.")
    log(f"Package verified ({size} bytes, sha256 {actual}).")


def safe_extract(package: str, destination: str) -> None:
    """Extract a ZIP while rejecting absolute paths and traversal entries."""
    root = os.path.realpath(destination)
    os.makedirs(root, exist_ok=True)
    with zipfile.ZipFile(package) as archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if not name or name.startswith("/") or ":" in name.split("/")[0]:
                raise RuntimeError(f"Unsafe path in update package: {name!r}")
            parts = [part for part in name.split("/") if part not in ("", ".")]
            if any(part == ".." for part in parts):
                raise RuntimeError(f"Unsafe path in update package: {name!r}")
            target = os.path.realpath(os.path.join(root, *parts))
            if target != root and not target.startswith(root + os.sep):
                raise RuntimeError(f"Unsafe path in update package: {name!r}")
            if info.is_dir() or name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with archive.open(info) as source, open(target, "wb") as output:
                shutil.copyfileobj(source, output)


def safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in ".-_" else "_"
                   for char in str(value))


def backup_data(destination: str) -> None:
    os.makedirs(destination, exist_ok=True)
    config = os.path.join(APP_DATA, "config.json")
    if os.path.isfile(config):
        shutil.copy2(config, os.path.join(destination, "config.json"))
    database = os.path.join(APP_DATA, "downloads.sqlite3")
    if os.path.isfile(database):
        try:
            with sqlite3.connect(database) as source, \
                 sqlite3.connect(os.path.join(destination, "downloads.sqlite3")) as target:
                source.backup(target)
        except sqlite3.Error as exc:
            log(f"Database backup skipped: {exc}")
    log(f"User data backed up to {destination}")


def move_with_retry(source: str, destination: str) -> None:
    last_error: OSError | None = None
    for _ in range(10):
        try:
            os.rename(source, destination)
            return
        except OSError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"Could not move {source} to {destination}: {last_error}")


def swap_install(install_dir: str, payload: str, old_version: str) -> str:
    os.makedirs(BACKUPS_DIR, exist_ok=True)
    backup = os.path.join(
        BACKUPS_DIR, f"{safe_name(old_version)}-{time.strftime('%Y%m%d-%H%M%S')}")
    if os.path.isdir(install_dir):
        move_with_retry(install_dir, backup)
        log(f"Previous build saved to {backup}")
    else:
        os.makedirs(backup, exist_ok=True)
        log("No previous build found; starting a fresh install directory.")
    try:
        move_with_retry(payload, install_dir)
    except Exception:
        if os.path.isdir(backup) and os.listdir(backup):
            move_with_retry(backup, install_dir)
        raise
    return backup


def restart_app(install_dir: str) -> None:
    executable = os.path.join(install_dir, "MyDM.exe")
    if not os.path.isfile(executable):
        raise RuntimeError(f"Updated MyDM.exe not found in {install_dir}")
    subprocess.Popen([executable], cwd=install_dir, close_fds=True,
                     creationflags=DETACHED_PROCESS | NEW_PROCESS_GROUP)
    log("Restarted MyDM.")


def marker_state() -> tuple[str, float]:
    try:
        with open(START_MARKER, encoding="utf-8") as source:
            data = json.load(source)
        return str(data.get("version") or ""), float(data.get("at") or 0)
    except (OSError, ValueError, TypeError):
        return "", 0.0


def wait_for_health(version: str, previous_at: float, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current, at = marker_state()
        if current == version and at > previous_at:
            return True
        time.sleep(0.5)
    return False


def rollback(backup: str, install_dir: str, restart: bool) -> None:
    log("Rolling back to the previous build.")
    stop_process("MyDM.exe")
    stop_process("MyDMHost.exe")
    if os.path.isdir(install_dir):
        for _ in range(10):
            try:
                shutil.rmtree(install_dir)
                break
            except OSError:
                time.sleep(0.5)
    if os.path.isdir(backup):
        move_with_retry(backup, install_dir)
        if restart:
            restart_app(install_dir)


def latest_backup() -> str | None:
    if not os.path.isdir(BACKUPS_DIR):
        return None
    candidates = [os.path.join(BACKUPS_DIR, name) for name in os.listdir(BACKUPS_DIR)]
    candidates = [path for path in candidates
                  if os.path.isfile(os.path.join(path, "MyDM.exe"))]
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


def prune_backups(keep: int = 2) -> None:
    if not os.path.isdir(BACKUPS_DIR):
        return
    candidates = [os.path.join(BACKUPS_DIR, name) for name in os.listdir(BACKUPS_DIR)]
    candidates.sort(key=os.path.getmtime, reverse=True)
    for path in candidates[keep:]:
        try:
            shutil.rmtree(path)
        except OSError:
            pass


def update_registered_version(install_dir: str, version: str) -> None:
    if sys.platform != "win32":
        return
    import winreg
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MyDMBeta"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path, 0,
                           winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
            registered = winreg.QueryValueEx(key, "InstallLocation")[0]
            if os.path.normcase(os.path.abspath(registered)) == os.path.normcase(
                    os.path.abspath(install_dir)):
                winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)
    except OSError:
        pass  # Older installations may not have an Apps & Features entry.


def main() -> int:
    global LOG_PATH
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", required=True)
    parser.add_argument("--package")
    parser.add_argument("--version", default="")
    parser.add_argument("--old-version", default="unknown")
    parser.add_argument("--pid", type=int, default=0)
    parser.add_argument("--sha256", default="")
    parser.add_argument("--size", type=int, default=0)
    parser.add_argument("--log", default=LOG_PATH)
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--no-health-check", action="store_true",
                        help="restart but do not wait for the startup marker")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()

    LOG_PATH = args.log
    if not acquire_lock():
        return 2
    try:
        if args.rollback:
            backup = latest_backup()
            if not backup:
                log("No backup available to restore.")
                return 1
            rollback(backup, os.path.abspath(args.install_dir), args.restart)
            return 0

        log(f"Starting update {args.old_version} -> {args.version} "
            f"(pid {args.pid}).")
        wait_for_pid(args.pid)
        stop_process("MyDMHost.exe")
        verify_package(args.package, args.sha256 or None, args.size or None)

        staging = os.path.join(
            UPDATES_DIR, safe_name(args.version or "update"), "extracted")
        if os.path.isdir(staging):
            shutil.rmtree(staging)
        os.makedirs(staging, exist_ok=True)
        safe_extract(args.package, staging)
        payload = os.path.join(staging, "payload")
        if os.path.isdir(payload):
            staging = payload
        if not os.path.isfile(os.path.join(staging, "MyDM.exe")):
            raise RuntimeError("The update package has no MyDM.exe at its root.")

        install_dir = os.path.abspath(args.install_dir)
        backup_data(os.path.join(
            BACKUPS_DIR, f"{safe_name(args.old_version)}-data"))
        backup = swap_install(install_dir, staging, args.old_version)
        _, previous_at = marker_state()
        if args.restart:
            restart_app(install_dir)
            if not args.no_health_check and not wait_for_health(
                    args.version, previous_at):
                rollback(backup, install_dir, restart=True)
                update_registered_version(install_dir, args.old_version)
                log("Update failed health check; previous build restored.")
                return 1
        update_registered_version(install_dir, args.version)
        prune_backups()
        log(f"Update to {args.version} completed.")
        return 0
    except Exception as exc:  # noqa: BLE001 - write failures to the update log
        log(f"Update failed: {exc}")
        return 1
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
