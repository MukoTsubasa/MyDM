"""Standalone MyDM installer.

Built with PyInstaller into MyDM-Setup-<version>.exe.  The package ZIP and the
updater executable are bundled as data, so the target machine needs no Python
and no separate download.  The user chooses the installation folder.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import zipfile

try:
    from tools import install_record
except ModuleNotFoundError:  # direct "python tools/mydm_installer.py"
    import install_record
try:
    from app.window import (enable_dpi_awareness, setup_window,
                            fit_window_to_content, dark_titlebar)
except ModuleNotFoundError:  # direct "python tools/mydm_installer.py"
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from app.window import (enable_dpi_awareness, setup_window,
                            fit_window_to_content, dark_titlebar)

LOCAL_DATA = os.environ.get(
    "LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
PROGRAM_FILES = os.environ.get("ProgramFiles", r"C:\Program Files")
DEFAULT_INSTALL_DIR = os.path.join(PROGRAM_FILES, "MyDM")
START_MENU_DIR = os.path.join(
    os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
    "Microsoft", "Windows", "Start Menu", "Programs", "MyDM")
APP_DATA = os.path.join(
    os.environ.get("APPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Roaming")),
    "MyDM")
HOST = "com.mydm.host"
DEFAULT_EXTENSION_ID = "nihibmlkjbinhokgdnchoennmdihbije"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def resource(relative: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, relative)


def payload_dir() -> str:
    return resource(os.path.join("payload"))


def find_payload() -> tuple[str, str, str]:
    folder = payload_dir()
    zips = [name for name in os.listdir(folder)
            if name.startswith("MyDM-") and name.endswith(".zip")]
    if not zips:
        raise RuntimeError("The installer package has no MyDM-*.zip payload.")
    zips.sort(reverse=True)
    package = os.path.join(folder, zips[0])
    match = re.search(r"MyDM-([0-9.]+)\.zip", zips[0])
    version = match.group(1) if match else zips[0]
    updater = os.path.join(folder, "MyDMUpdater.exe")
    if not os.path.isfile(updater):
        raise RuntimeError("The installer package has no MyDMUpdater.exe payload.")
    return package, updater, version


def require_admin() -> None:
    """Program Files installs need elevation; the EXE manifest also requests it."""
    if sys.platform != "win32":
        return
    try:
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise RuntimeError(
                "Administrator rights are required. Right-click MyDM-Setup and "
                "choose 'Run as administrator'.")
    except AttributeError:
        pass


def stop_processes() -> None:
    for name in ("MyDM.exe", "MyDMHost.exe"):
        try:
            subprocess.run(["taskkill", "/F", "/IM", name],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW, check=False)
        except OSError:
            pass
    time.sleep(0.5)


def safe_extract(package: str, destination: str, progress=None) -> None:
    root = os.path.realpath(destination)
    os.makedirs(root, exist_ok=True)
    with zipfile.ZipFile(package) as archive:
        files = [info for info in archive.infolist() if not info.is_dir()]
        total = max(1, sum(info.file_size for info in files))
        copied = 0
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if not name or name.startswith("/") or ":" in name.split("/")[0]:
                raise RuntimeError(f"Unsafe path in package: {name!r}")
            parts = [part for part in name.split("/") if part not in ("", ".")]
            if any(part == ".." for part in parts):
                raise RuntimeError(f"Unsafe path in package: {name!r}")
            target = os.path.realpath(os.path.join(root, *parts))
            if target != root and not target.startswith(root + os.sep):
                raise RuntimeError(f"Unsafe path in package: {name!r}")
            if info.is_dir() or name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if progress:
                progress(copied / total, f"Copying {name}")
            with archive.open(info) as source, open(target, "wb") as output:
                while chunk := source.read(1024 * 1024):
                    output.write(chunk)
                    copied += len(chunk)
                    if progress:
                        progress(min(copied / total, 1.0), f"Copying {name}")


def powershell(command: str) -> None:
    encoded = base64.b64encode(command.encode("utf-16le")).decode("ascii")
    subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", encoded],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=CREATE_NO_WINDOW, check=False)


def create_shortcut(path: str, target: str, workdir: str, description: str) -> None:
    def quote(value: str) -> str:
        return value.replace("'", "''")
    command = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$lnk = $ws.CreateShortcut('{quote(path)}'); "
        f"$lnk.TargetPath = '{quote(target)}'; "
        f"$lnk.WorkingDirectory = '{quote(workdir)}'; "
        f"$lnk.Description = '{quote(description)}'; "
        "$lnk.Save()")
    powershell(command)


def register_host(install_dir: str, extension_id: str) -> str:
    host_exe = os.path.join(install_dir, "MyDMHost.exe")
    if not os.path.isfile(host_exe):
        return ""
    os.makedirs(APP_DATA, exist_ok=True)
    manifest = os.path.join(APP_DATA, HOST + ".json")
    data = {
        "name": HOST,
        "description": "MyDM native messaging host",
        "path": os.path.abspath(host_exe),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id.lower()}/"],
        "allowed_extensions": ["mydm@example.com"],
    }
    temporary = manifest + ".tmp"
    with open(temporary, "w", encoding="utf-8") as output:
        json.dump(data, output, indent=2)
    os.replace(temporary, manifest)
    try:
        import winreg
        roots = [
            r"Software\Google\Chrome\NativeMessagingHosts",
            r"Software\Microsoft\Edge\NativeMessagingHosts",
            r"Software\Mozilla\NativeMessagingHosts",
        ]
        for base in roots:
            key = base + "\\" + HOST
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                winreg.SetValue(handle, "", winreg.REG_SZ, manifest)
    except (ImportError, OSError):
        pass
    return manifest


def set_autostart(enabled: bool, install_dir: str) -> None:
    try:
        import winreg
        root = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, "MyDM", 0, winreg.REG_SZ,
                                  f'"{os.path.join(install_dir, "MyDM.exe")}"')
            else:
                try:
                    winreg.DeleteValue(key, "MyDM")
                except OSError:
                    pass
    except (ImportError, OSError):
        pass


def install(destination: str, *, shortcut: bool, host: bool,
            autostart: bool, launch: bool, extension_id: str,
            start_menu: bool = True, progress=None, mode: str = "auto") -> str:
    require_admin()
    package, updater, version = find_payload()
    destination = os.path.abspath(os.path.expanduser(destination))
    if not destination or os.path.dirname(destination) == destination:
        raise RuntimeError("Choose a real installation folder, not a drive root.")
    if destination.lower() == os.path.abspath(payload_dir()).lower():
        raise RuntimeError("Do not install into the installer's own payload folder.")
    existing = install_record.inspect(destination)
    known = install_record.registered()
    if known and os.path.normcase(known["path"]) != os.path.normcase(destination):
        raise RuntimeError(
            f"MyDM is already installed at {known['path']}. "
            "Uninstall that copy before installing to a different folder.")
    if existing and mode != "overwrite":
        if (existing["version"] == "unknown" or
                install_record.version_parts(version) <=
                install_record.version_parts(existing["version"])):
            raise RuntimeError(
                f"MyDM {existing['version']} is already installed here. "
                "Select Overwrite existing installation to continue.")

    if progress:
        progress(0, "Preparing installation...")
    stop_processes()
    if os.path.isfile(os.path.join(destination, "MyDM.exe")):
        backups = os.path.join(LOCAL_DATA, "MyDM", "backups")
        backup = os.path.join(backups, f"installer-{time.strftime('%Y%m%d-%H%M%S')}")
        if progress:
            progress(0, "Backing up existing installation...")
        shutil.copytree(destination, backup, dirs_exist_ok=True)

    os.makedirs(destination, exist_ok=True)
    safe_extract(package, destination, progress)
    executable = os.path.join(destination, "MyDM.exe")
    if not os.path.isfile(executable):
        raise RuntimeError("The package did not contain MyDM.exe.")

    # Keep a copy where it is discoverable. The *running* helper must still
    # live outside this directory so it can rename the installed tree.
    shutil.copy2(updater, os.path.join(destination, "MyDMUpdater.exe"))
    updater_dir = os.path.join(LOCAL_DATA, "MyDM", "updater")
    os.makedirs(updater_dir, exist_ok=True)
    if progress:
        progress(1, "Installing update helper...")
    shutil.copy2(updater, os.path.join(updater_dir, "MyDMUpdater.exe"))
    uninstall_source = os.path.join(payload_dir(), "MyDMUninstall.exe")
    if not os.path.isfile(uninstall_source):
        raise RuntimeError("Installer payload has no MyDMUninstall.exe.")
    uninstall_dir = os.path.join(LOCAL_DATA, "MyDM", "uninstaller")
    os.makedirs(uninstall_dir, exist_ok=True)
    uninstaller = os.path.join(uninstall_dir, "MyDMUninstall.exe")
    shutil.copy2(uninstall_source, uninstaller)
    install_record.write(destination, version, uninstaller)

    if host:
        register_host(destination, extension_id)
    set_autostart(autostart, destination)
    if shortcut:
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        if os.path.isdir(desktop):
            create_shortcut(os.path.join(desktop, "MyDM.lnk"), executable,
                            destination, f"MyDM {version} beta")
    if start_menu:
        os.makedirs(START_MENU_DIR, exist_ok=True)
        create_shortcut(os.path.join(START_MENU_DIR, "MyDM.lnk"), executable,
                        destination, f"MyDM {version} Beta")
        create_shortcut(os.path.join(START_MENU_DIR, "Uninstall MyDM.lnk"),
                        uninstaller, uninstall_dir, "Uninstall MyDM Beta")
    if progress:
        progress(1, "Installation complete.")
    if launch:
        subprocess.Popen([executable], cwd=destination, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return version


def add_completion_button(progress_frame, root, label: str, command) -> ttk.Button:
    """Add a completion button and grow the window so it stays visible."""
    button = ttk.Button(progress_frame, text=label, command=command)
    button.pack(anchor="e", pady=(12, 0))
    root.update_idletasks()
    fit_window_to_content(root, margin_x=6, margin_y=6)
    return button


def run_gui() -> int:
    _package, _updater, version = find_payload()
    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    scale = setup_window(root, 540, 340,
                         title=f"Install MyDM {version} Beta")
    px = lambda value: max(1, round(value * scale))

    frame = ttk.Frame(root, padding=px(10))
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text=f"Install MyDM {version} Beta",
              font=("TkDefaultFont", 11, "bold")).grid(
                  row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
    ttk.Label(frame, text="Destination folder:").grid(row=1, column=0, sticky="w")

    known = install_record.registered()
    destination = tk.StringVar(value=known["path"] if known else DEFAULT_INSTALL_DIR)
    ttk.Entry(frame, textvariable=destination, width=42).grid(
        row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))

    def browse():
        chosen = filedialog.askdirectory(parent=root, initialdir=os.path.expanduser("~"))
        if chosen:
            destination.set(os.path.normpath(chosen))

    ttk.Button(frame, text="Browse…", command=browse).grid(row=2, column=2, padx=(6, 0))
    existing_label = ttk.Label(frame, text="", wraplength=px(360))
    existing_label.grid(row=3, column=0, columnspan=3, sticky="w")
    mode = tk.StringVar(value="")
    choices = ttk.Frame(frame)
    choices.grid(row=4, column=0, columnspan=3, sticky="w")
    update_choice = ttk.Radiobutton(choices, text="Update existing installation",
                                    variable=mode, value="auto")
    update_choice.pack(side="left")
    ttk.Radiobutton(choices, text="Overwrite / repair installation",
                    variable=mode, value="overwrite").pack(side="left", padx=(14, 0))

    def update_existing_label(*_):
        found = install_record.inspect(destination.get())
        if not found:
            existing_label.configure(text="New installation")
            choices.grid_remove()
            mode.set("auto")
            return
        newer = install_record.version_parts(version) > install_record.version_parts(
            found["version"])
        existing_label.configure(text=f"Existing MyDM installation: {found['version']}")
        choices.grid()
        update_choice.configure(state="normal" if newer else "disabled")
        mode.set("auto" if newer else "")

    destination.trace_add("write", update_existing_label)
    update_existing_label()
    shortcut = tk.BooleanVar(value=True)
    start_menu = tk.BooleanVar(value=True)
    host = tk.BooleanVar(value=True)
    autostart = tk.BooleanVar(value=False)
    launch = tk.BooleanVar(value=True)
    ttk.Checkbutton(frame, text="Create Desktop shortcut", variable=shortcut).grid(
        row=5, column=0, columnspan=3, sticky="w")
    ttk.Checkbutton(frame, text="Create Start Menu folder", variable=start_menu).grid(
        row=6, column=0, columnspan=3, sticky="w")
    ttk.Checkbutton(frame, text="Register browser native host", variable=host).grid(
        row=7, column=0, columnspan=3, sticky="w")
    ttk.Checkbutton(frame, text="Launch on Windows startup", variable=autostart).grid(
        row=8, column=0, columnspan=3, sticky="w")
    ttk.Checkbutton(frame, text="Open MyDM after install", variable=launch).grid(
        row=9, column=0, columnspan=3, sticky="w")
    events = queue.Queue()

    def show_progress():
        chosen = destination.get().strip()
        if not chosen:
            messagebox.showerror("MyDM installer", "Choose an installation folder.", parent=root)
            return
        if not mode.get():
            messagebox.showerror("MyDM installer",
                                 "Select Overwrite to replace this installed version.",
                                 parent=root)
            return
        options = dict(shortcut=shortcut.get(), start_menu=start_menu.get(),
                       host=host.get(), autostart=autostart.get(),
                       launch=False, extension_id=DEFAULT_EXTENSION_ID,
                       mode=mode.get())
        frame.destroy()
        progress_frame = ttk.Frame(root, padding=px(10))
        progress_frame.pack(fill="both", expand=True)
        ttk.Label(progress_frame, text=f"Installing MyDM {version} Beta",
                  font=("TkDefaultFont", 11, "bold")).pack(anchor="w", pady=(0, 10))
        ttk.Label(progress_frame, text=f"Destination: {chosen}",
                  wraplength=px(360)).pack(anchor="w", pady=(0, 10))
        bar = ttk.Progressbar(progress_frame, length=px(340), maximum=100)
        bar.pack(fill="x", pady=(0, 8))
        detail = ttk.Label(progress_frame, text="Preparing installation...",
                           wraplength=px(360))
        detail.pack(anchor="w")
        fit_window_to_content(root, margin_x=6, margin_y=6)

        def worker():
            try:
                install(chosen, **options,
                        progress=lambda fraction, text: events.put(("progress", fraction, text)))
                events.put(("done", None, None))
            except Exception as exc:
                events.put(("error", None, str(exc)))

        def finish():
            if launch.get():
                executable = os.path.join(os.path.abspath(chosen), "MyDM.exe")
                try:
                    subprocess.Popen([executable], cwd=os.path.dirname(executable),
                                     close_fds=True)
                except OSError as exc:
                    messagebox.showerror("MyDM installer", str(exc), parent=root)
                    return
            root.destroy()

        def pump():
            try:
                while True:
                    kind, fraction, text = events.get_nowait()
                    if kind == "progress":
                        bar["value"] = fraction * 100
                        detail.configure(text=text)
                    elif kind == "error":
                        detail.configure(text=f"Installation failed: {text}")
                        messagebox.showerror("MyDM installer", text, parent=root)
                        add_completion_button(progress_frame, root, "Close", root.destroy)
                        return
                    elif kind == "done":
                        bar["value"] = 100
                        detail.configure(text="Installation complete.")
                        messagebox.showinfo("MyDM installer",
                                            f"MyDM {version} Beta was installed successfully.",
                                            parent=root)
                        add_completion_button(progress_frame, root, "Finish", finish)
                        return
            except queue.Empty:
                root.after(60, pump)

        threading.Thread(target=worker, daemon=True).start()
        root.after(60, pump)

    ttk.Button(frame, text="Install", command=show_progress).grid(
        row=10, column=2, pady=(8, 0))
    ttk.Button(frame, text="Cancel", command=root.destroy).grid(
        row=10, column=1, pady=(8, 0), padx=(0, 6))
    fit_window_to_content(root, margin_x=6, margin_y=6)
    dark_titlebar(root)
    root.mainloop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", help="install without showing the GUI")
    parser.add_argument("--extension-id", default=DEFAULT_EXTENSION_ID)
    parser.add_argument("--no-shortcut", action="store_true")
    parser.add_argument("--no-start-menu", action="store_true")
    parser.add_argument("--no-host", action="store_true")
    parser.add_argument("--no-launch", action="store_true")
    parser.add_argument("--startup", action="store_true")
    parser.add_argument("--replace", action="store_true",
                        help="explicitly overwrite a same-version or older installation")
    args = parser.parse_args()
    if not args.install_dir:
        return run_gui()
    try:
        version = install(args.install_dir, shortcut=not args.no_shortcut,
                          host=not args.no_host, autostart=args.startup,
                          launch=not args.no_launch, extension_id=args.extension_id,
                          start_menu=not args.no_start_menu,
                          mode="overwrite" if args.replace else "auto")
    except Exception as exc:  # noqa: BLE001
        print(f"Install failed: {exc}", file=sys.stderr)
        return 1
    print(f"Installed MyDM {version} to {os.path.abspath(args.install_dir)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
