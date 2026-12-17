"""Compare idle GUI memory with matching, disposable per-user state.

Run from the MyDM project root: python native/benchmark.py --jobs 200
The installed Python executable is only launched when supplied explicitly with
--python-exe; no real download database or config is used.
"""

import argparse
import ctypes
import json
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from ctypes import wintypes

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.state import StateStore


class MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def cpu_seconds(handle):
    filetime = wintypes.FILETIME
    created, exited, kernel, user = (filetime() for _ in range(4))
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetProcessTimes.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(filetime), ctypes.POINTER(filetime),
        ctypes.POINTER(filetime), ctypes.POINTER(filetime))
    if not api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                               ctypes.byref(kernel), ctypes.byref(user)):
        raise ctypes.WinError(ctypes.get_last_error())
    return sum((part.dwHighDateTime << 32) | part.dwLowDateTime
               for part in (kernel, user)) / 10_000_000


def seed_profile(environ, jobs, port, native):
    config_dir = pathlib.Path(environ["APPDATA"]) / "MyDM"
    config_dir.mkdir()
    folder = pathlib.Path(environ["USERPROFILE"]) / "Downloads"
    folder.mkdir()
    config = config_dir / "config.json"
    config.write_text(json.dumps({"port": port, "download_dir": str(folder),
                                  "auto_check_updates": False, "theme": "dark"}),
                      encoding="utf-8")
    if not jobs:
        return
    source = config_dir / "downloads.sqlite3"
    with closing(StateStore(str(source))) as state:
        for i in range(jobs):
            name = f"history-{i:04}.txt"
            target = folder / name
            target.write_bytes(b"x" * 1024)
            state.create_job(dict(
                id=str(i + 1), url=f"https://example.invalid/{name}", filename=name,
                dest_dir=str(folder), final_path=str(target), temp_path=str(target) + ".part",
                status="completed", total_size=1024, bytes_downloaded=1024,
                etag='"fixture"', category="Documents", created_at=1700000000 + i))
    if native:
        db = pathlib.Path(environ["LOCALAPPDATA"]) / "MyDM/native-preview.sqlite3"
        db.parent.mkdir()
        subprocess.run([native, "--migrate-python-config", config,
                        "--python-downloads", source], env=environ, timeout=60,
                       check=True, capture_output=True)
        with closing(sqlite3.connect(db)) as conn:
            count, = conn.execute("SELECT COUNT(*) FROM native_jobs "
                                  "WHERE status='completed' AND done=size").fetchone()
        if count != jobs:
            raise RuntimeError(f"Imported {count}/{jobs} completed jobs")


def measure(exe: pathlib.Path, jobs, seconds, is_native):
    with tempfile.TemporaryDirectory(prefix="mydm-idle-") as home:
        environ = dict(os.environ)
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(home) / key
            path.mkdir()
            environ[key] = str(path)
        # A real MyDM may already be listening on 20260. Give the isolated
        # Python instance its own port so its IPC server actually starts.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        seed_profile(environ, jobs, port, exe if is_native else None)
        proc = subprocess.Popen([str(exe)], env=environ)
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.WaitForInputIdle.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            if user32.WaitForInputIdle(proc._handle, 15000):
                raise RuntimeError(f"{exe.name} did not reach GUI idle")
            time.sleep(2)  # give both GUIs time to restore and render the list
            if proc.poll() is not None:
                raise RuntimeError(f"{exe.name} exited during startup: {proc.returncode}")
            if is_native:
                user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
                user32.FindWindowW.restype = wintypes.HWND
                window = user32.FindWindowW("MyDMNativePreview", None)
                user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
                if pid.value != proc.pid:
                    raise RuntimeError("Isolated preview did not own the main window")
                user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
                user32.GetDlgItem.restype = wintypes.HWND
                user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT,
                                                wintypes.WPARAM, wintypes.LPARAM)
                listing = user32.GetDlgItem(window, 103)
                if not listing or user32.SendMessageW(listing, 0x1004, 0, 0) != jobs:
                    raise RuntimeError("Preview displayed an unexpected history count")
            else:
                marker = pathlib.Path(environ["APPDATA"]) / "MyDM/last-start.json"
                if json.loads(marker.read_text(encoding="utf-8"))["pid"] != proc.pid:
                    raise RuntimeError("Python GUI did not start in the disposable profile")
            counters = MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = (
                wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
            if not psapi.GetProcessMemoryInfo(
                    proc._handle, ctypes.byref(counters), counters.cb):
                raise ctypes.WinError(ctypes.get_last_error())
            before_cpu, before_time = cpu_seconds(proc._handle), time.perf_counter()
            time.sleep(seconds)
            if proc.poll() is not None:
                raise RuntimeError(f"{exe.name} exited during measurement")
            percent = 100 * (cpu_seconds(proc._handle) - before_cpu) / (
                time.perf_counter() - before_time)
            return (counters.PrivateUsage, counters.WorkingSetSize,
                    exe.stat().st_size, percent)
        finally:
            if proc.poll() is None:
                proc.terminate()  # only our own isolated, idle benchmark process
            proc.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-exe", type=pathlib.Path,
                        help="optional installed Python MyDM.exe to compare")
    parser.add_argument("--native-exe", type=pathlib.Path,
                        default=ROOT / "native/out/MyDMNative.exe")
    parser.add_argument("--jobs", type=int, default=0, help="completed history rows (0–2000)")
    parser.add_argument("--seconds", type=int, default=5, help="idle sample duration")
    args = parser.parse_args()
    if not 0 <= args.jobs <= 2000 or args.seconds < 1:
        parser.error("Use 0–2000 jobs and a positive duration")
    executables = [(args.native_exe, True)]
    if args.python_exe:
        executables.append((args.python_exe, False))
    for exe, is_native in executables:
        if not exe.is_file():
            parser.error(f"Executable not found: {exe}")
        private, working, size, cpu = measure(exe.resolve(), args.jobs, args.seconds, is_native)
        print(f"{exe.name} ({args.jobs} completed, {args.seconds}s): "
              f"private={private / 1024**2:.1f} MiB, "
              f"working set={working / 1024**2:.1f} MiB, "
              f"idle CPU={cpu:.2f}% of one core, exe={size / 1024**2:.1f} MiB")


if __name__ == "__main__":
    main()
