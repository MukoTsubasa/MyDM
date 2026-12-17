"""Standalone elevated MyDM uninstaller (no Python installation required)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

try:
    from tools import install_record
except ModuleNotFoundError:  # direct "python tools/mydm_uninstaller.py"
    import install_record
try:
    from app.window import enable_dpi_awareness, setup_window
except ModuleNotFoundError:  # direct "python tools/mydm_uninstaller.py"
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.window import enable_dpi_awareness, setup_window

LOCAL_DATA = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
APP_DATA = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "MyDM")
START_MENU = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                          "Microsoft", "Windows", "Start Menu", "Programs", "MyDM")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def unregister_host(install_dir: str) -> None:
    manifest = os.path.join(APP_DATA, "com.mydm.host.json")
    try:
        with open(manifest, encoding="utf-8-sig") as source:
            host = json.load(source).get("path", "")
        if os.path.normcase(os.path.abspath(host)) != os.path.normcase(
                os.path.join(install_dir, "MyDMHost.exe")):
            return
    except (OSError, ValueError, TypeError):
        return
    if sys.platform == "win32":
        import winreg
        for name in ("Google\\Chrome", "Microsoft\\Edge", "Mozilla"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER,
                                 rf"Software\{name}\NativeMessagingHosts\com.mydm.host")
            except OSError:
                pass
    os.remove(manifest)


def _remove_file(path: str) -> None:
    if os.path.isfile(path):
        os.remove(path)


def uninstall(install_dir: str, *, keep_settings: bool = True) -> None:
    install_dir = os.path.abspath(install_dir)
    if not install_record.inspect(install_dir):
        raise RuntimeError(f"No MyDM installation found at {install_dir}")
    if os.path.dirname(install_dir) == install_dir:
        raise RuntimeError("Refusing to remove a drive root.")
    if sys.platform == "win32":
        import winreg
        for name in ("MyDM.exe", "MyDMHost.exe"):
            subprocess.run(["taskkill", "/F", "/IM", name], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW)
        key_name = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name, 0,
                               winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
                command = winreg.QueryValueEx(key, "MyDM")[0].strip('"')
                if os.path.normcase(command) == os.path.normcase(
                        os.path.join(install_dir, "MyDM.exe")):
                    winreg.DeleteValue(key, "MyDM")
        except OSError:
            pass
    unregister_host(install_dir)
    install_record.remove(install_dir)
    shutil.rmtree(install_dir)

    _remove_file(os.path.join(os.path.expanduser("~"), "Desktop", "MyDM.lnk"))
    for link in ("MyDM.lnk", "Uninstall MyDM.lnk"):
        _remove_file(os.path.join(START_MENU, link))
    try:
        os.rmdir(START_MENU)  # only if it contains nothing else
    except OSError:
        pass

    base = os.path.join(LOCAL_DATA, "MyDM")
    for name in ("updater", "updates", "backups"):
        folder = os.path.join(base, name)
        if os.path.isdir(folder):
            shutil.rmtree(folder)
    _remove_file(os.path.join(base, "update.log"))
    if not keep_settings and os.path.isdir(APP_DATA):
        shutil.rmtree(APP_DATA)
    # The user-created release feed and downloaded files are never deleted.


def _remove_self_later() -> None:
    """Let cmd remove this external helper after its process exits."""
    path = os.path.abspath(sys.executable)
    expected = os.path.join(LOCAL_DATA, "MyDM", "uninstaller", "MyDMUninstall.exe")
    if os.path.normcase(path) != os.path.normcase(expected):
        return
    parent = os.path.dirname(path)
    script = (f'ping -n 3 127.0.0.1 >nul & del /f /q "{path}" & '
              f'rmdir "{parent}"')
    subprocess.Popen(["cmd.exe", "/d", "/c", script],
                     creationflags=CREATE_NO_WINDOW,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", help="installed MyDM folder")
    parser.add_argument("--full", action="store_true",
                        help="also remove settings and download history")
    parser.add_argument("--yes", action="store_true",
                        help="uninstall without the confirmation window")
    args = parser.parse_args()
    record = install_record.registered()
    folder = args.install_dir or (record["path"] if record else "")
    if not folder or not install_record.inspect(folder):
        if not args.yes:
            enable_dpi_awareness()
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("MyDM uninstall", "No installed MyDM was found.", parent=root)
            root.destroy()
        return 1
    if args.yes:
        try:
            uninstall(folder, keep_settings=not args.full)
        except (OSError, RuntimeError) as exc:
            print(f"Uninstall failed: {exc}", file=sys.stderr)
            return 1
        _remove_self_later()
        return 0

    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    scale = setup_window(root, 440, 250, title="Uninstall MyDM Beta")
    px = lambda value: max(1, round(value * scale))

    frame = ttk.Frame(root, padding=px(14))
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Uninstall MyDM Beta",
              font=("TkDefaultFont", 11, "bold")).pack(anchor="w", pady=(0, 8))
    ttk.Label(frame, text=f"Installed at: {folder}",
              wraplength=px(380)).pack(anchor="w", pady=(0, 8))
    keep = tk.BooleanVar(value=True)
    ttk.Checkbutton(frame, variable=keep, text="Keep settings and download history").pack(
        anchor="w", pady=(0, 8))
    ttk.Label(frame, text="Downloaded files outside the app folder will not be deleted.",
              wraplength=px(380)).pack(anchor="w")

    def execute():
        if not keep.get() and not messagebox.askyesno(
                "Full uninstall", "Delete MyDM settings and download history?",
                parent=root):
            return
        try:
            uninstall(folder, keep_settings=keep.get())
        except (OSError, RuntimeError) as exc:
            messagebox.showerror("MyDM uninstall", str(exc), parent=root)
            return
        messagebox.showinfo("MyDM uninstall", "MyDM has been uninstalled.", parent=root)
        root.destroy()
        _remove_self_later()

    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e", pady=(12, 0))
    ttk.Button(buttons, text="Cancel", command=root.destroy).pack(side="right")
    ttk.Button(buttons, text="Uninstall", command=execute).pack(side="right", padx=8)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
