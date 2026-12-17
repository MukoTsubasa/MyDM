"""IDM-style Tkinter UI for MyDM.

Layout mirrors the reference screenshot: dark toolbar, category tree on the
left, and a task list with File Name / Size / Status / Time left / Transfer
rate / Last Try Date / Description columns.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import DownloadEngine
from core import sounds as event_sounds
from core.categories import DEFAULT_RULES
from core.network import configure_proxy
from core.policy import allowed as capture_allowed
from core.utils import (APPDATA_DIR, filename_from_url, format_eta, format_size,
                        format_speed, resolve_filename, unique_path)
from app import dialogs
from app.recycle import recycle_file
from app import updater as app_updater
from app.config_store import ConfigError, ConfigStore
from app.ipc import IPCServer
from app.progress import ConnectionSlots, segment_spans
from app.refresh_wait import RefreshWait
from app.generate_icons import PALETTE, make_icon
from app.toolbar_icons import draw_toolbar_icon
try:
    from app.pillow_icons import render_toolbar_icon_png
except ImportError:  # Pillow is optional; canvas line-art remains the fallback.
    render_toolbar_icon_png = None
from app.windows_icons import associated_icon_png
from app.windows_drag import FileLocation, relocated_path
from app.tray import TrayIcon
from app.windows_ui import system_ui_font
from app.theme import (BG, HEADER_BG, TOOLBAR_BG, ROW_BG, ROW_ODD, HOVER_BG,
                       FG, MUTED, DISABLED_FG, ACCENT, EDGE, BLUE, SELECTED, THEMES,
                       style_dialog)
from app import theme as ui_theme
from app.window import (dark_titlebar, center_dialog, monitor_dpi, monitor_work_area,
                        show_capture_dialog, sync_titlebars)
from app.version import (APP_VERSION, CHANNEL, APP_DIR, IS_FROZEN,
                         resource_path, write_start_marker)

APP_NAME = "MyDM"
CONFIG_PATH = os.path.join(APPDATA_DIR, "config.json")
DEFAULT_DOWNLOAD_DIR = os.path.join(os.path.expanduser("~"), "Downloads")
LOCAL_APP_DATA = os.environ.get(
    "LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
DEFAULT_TEMP_DIR = (os.path.join(LOCAL_APP_DATA, "MyDM", "temp") if sys.platform == "win32"
                    else os.path.join(os.path.expanduser("~"), "MyDM temp"))

COLUMNS = ("id", "name", "size", "status", "eta", "rate", "date", "desc")
HEADINGS = {
    "id": ("", 0), "name": ("File Name", 210),
    "size": ("Size", 65), "status": ("Status", 60), "eta": ("Time left", 60),
    "rate": ("Transfer rate", 75), "date": ("Last Try Date", 80),
    "desc": ("Description", 180),
}
# The icon and filename share Treeview's #0 column; keep enough room for
# both even when an older layout saved a narrower data-column width.
NAME_MIN_WIDTH = 160
TOOLBAR_ACTIONS = [
    ("Add URL", "add", "#69c977", "add_url"),
    ("Resume", "resume", "#4a9ad6", "resume"),
    ("Stop", "stop", "#9ca4af", "pause"),
    ("Stop All", "stop_all", "#9ca4af", "stop_all"),
    ("Delete", "delete", "#dc6b72", "remove"),
    ("Delete C...", "clear_done", "#dc6b72", "clear_completed"),
    ("Options", "options", "#aa91cb", "settings"),
    ("Scheduler", "scheduler", "#d9ac48", "scheduler"),
    ("Start Qu...", "start_queue", "#5caacc", "start_queue"),
    ("Stop Qu...", "stop_queue", "#5caacc", "stop_queue"),
    ("Grabber", "grabber", "#b896ca", "grabber"),
    ("Tell a Friend", "friend", "#d290ae", "tell_friend"),
]
TOOLBAR_SEPARATORS = {"Options", "Start Qu...", "Grabber"}


def enable_dpi_awareness() -> None:
    """Avoid Windows bitmap-scaling an entire Tk window on high-DPI monitors."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def windows_dpi(window: tk.Misc) -> int:
    """Get the window's monitor DPI, with Tk's display scale as fallback."""
    if sys.platform == "win32":
        try:
            import ctypes
            dpi = ctypes.windll.user32.GetDpiForWindow(int(window.wm_frame(), 0))
            if dpi:
                return dpi
        except (AttributeError, OSError, ValueError, tk.TclError):
            pass
    return round(float(window.tk.call("tk", "scaling")) * 72)


def _config_defaults() -> dict:
    return {
        "download_dir": DEFAULT_DOWNLOAD_DIR, "threads": 8,
        "max_concurrent": 3, "port": 20260, "global_speed": 0,
        "temp_dir": DEFAULT_TEMP_DIR,
        "show_completion_notification": True,
        "show_file_info": True, "progress_view": "normal",
        "show_queue_panel": False, "clipboard_monitor": True,
        "launch_on_startup": False, "force_key": "ctrl",
        "prevent_key": "alt", "allowed_extensions": "",
        "blocked_sites": "", "blocked_urls": "",
        "host_threads": {}, "remember_category": True,
        "server_file_date": False, "ignore_last_modified": False,
        "manual_user_agent": "", "proxy_url": "", "proxy_bypass": "",
        "site_logins": [], "sounds": {}, "queues": {},
        "categories": {}, "sort_column": "added",
        "sort_ascending": True, "show_categories": True,
        "column_order": list(COLUMNS[1:]),
        "column_visible": list(COLUMNS[1:]), "column_widths": {},
        "toolbar_scale": 1.0, "toolbar_buttons": [], "toolbar_order": [],
        "show_details": False, "window_geometry": "",
        "selected_queue": "Default", "speed_limiter_on": False, "theme": "dark",
        "show_drop_target": False, "double_click_action": "properties",
        "update_feed": "", "update_channel": CHANNEL,
        "auto_check_updates": False, "last_update_check": 0.0,
        "skipped_version": "",
    }


def _ensure_writable_dir(path: str) -> bool:
    """Create and probe a folder; a missing drive must not break startup."""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".mydm-write-test")
        with open(probe, "wb") as output:
            output.write(b"")
        os.remove(probe)
        return True
    except OSError:
        return False


def load_config() -> dict:
    defaults = _config_defaults()
    global CONFIG_LOAD_ERROR
    CONFIG_LOAD_ERROR = ""
    store = ConfigStore(CONFIG_PATH, defaults)
    try:
        config = store.load(strict=True)
    except ConfigError as exc:
        CONFIG_LOAD_ERROR = str(exc)
        config = store.defaults
    if not _ensure_writable_dir(config["download_dir"]):
        config["download_dir"] = DEFAULT_DOWNLOAD_DIR
        _ensure_writable_dir(DEFAULT_DOWNLOAD_DIR)
    if not _ensure_writable_dir(config.get("temp_dir") or DEFAULT_TEMP_DIR):
        config["temp_dir"] = DEFAULT_TEMP_DIR
        _ensure_writable_dir(DEFAULT_TEMP_DIR)
    return config


def save_config(config: dict, *, strict: bool = False) -> bool:
    """Persist settings atomically.  A failed save is never silent."""
    ok = ConfigStore(CONFIG_PATH, _config_defaults()).save(config, strict=strict)
    if not ok:
        print(f"MyDM: could not save settings to {CONFIG_PATH}", file=sys.stderr)
    return ok


class AddUrlDialog(tk.Toplevel):
    def __init__(self, master, config: dict, queues: list[str],
                 refresh_capture=None):
        super().__init__(master)
        self.withdraw()
        self.title("Add URL")
        style_dialog(self)
        self.resizable(False, False)
        self.result = None
        self.refresh_capture = refresh_capture
        self._claimed_refresh = False
        self._preview_token = 0
        self._auto_name = ""
        self._preview_results: queue.Queue[tuple[int, str, str, int]] = queue.Queue()
        frame = ttk.Frame(self, padding=14)
        frame.grid(sticky="ew")
        self.columnconfigure(0, weight=1)

        ttk.Label(frame, text="URL:").grid(row=0, column=0, sticky="w")
        self.url = ttk.Entry(frame, width=58)
        self.url.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(2, 8))
        ttk.Label(frame, text="File name (optional):").grid(row=2, column=0, sticky="w")
        self.name = ttk.Entry(frame, width=42)
        self.name.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(2, 8))
        self.preview_size = ttk.Label(frame, text="Size: —", foreground=MUTED)
        self.preview_size.grid(row=2, column=2, columnspan=2, sticky="e")
        self.url.bind("<KeyRelease>", self._schedule_preview)
        self.url.bind("<<Paste>>", lambda _: self.after(50, self._schedule_preview))
        ttk.Label(frame, text="Captured from (source page, for link refresh):").grid(row=4, column=0,
                                                                                    sticky="w")
        self.source = ttk.Entry(frame, width=58)
        self.source.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(2, 8))

        ttk.Label(frame, text="Threads:").grid(row=6, column=0, sticky="w")
        self.threads = ttk.Spinbox(frame, from_=1, to=32, width=6)
        self.threads.set(str(config["threads"]))
        self.threads.grid(row=6, column=1, sticky="w")
        ttk.Label(frame, text="Queue:").grid(row=6, column=2, sticky="w", padx=(12, 0))
        self.queue = ttk.Combobox(frame, values=queues, width=12,
                                  state="readonly")
        self.queue.set(queues[0] if queues else "Default")
        self.queue.grid(row=6, column=3, sticky="w")
        ttk.Label(frame, text="Speed limit (KB/s):").grid(row=7, column=0, sticky="w")
        self.speed = ttk.Entry(frame, width=9)
        self.speed.insert(0, "0")
        self.speed.grid(row=7, column=1, sticky="w")

        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=4, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(buttons, text="Add", style="Accent.TButton",
                   command=self._ok).pack(side="right")
        self.url.focus_set()
        self.bind("<Return>", lambda _: self._ok())
        center_dialog(self, master)

    def _schedule_preview(self, _event=None):
        self._preview_token += 1
        token = self._preview_token
        url = self.url.get().strip()
        self.preview_size.configure(text="Size: —")
        if not url.startswith(("http://", "https://")):
            return
        self.after(300, lambda: self._start_preview(token, url))

    def _start_preview(self, token: int, url: str):
        if not self.winfo_exists() or token != self._preview_token:
            return

        def worker():
            import urllib.request
            name, size = "", 0
            try:
                request = urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"})
                with urllib.request.urlopen(request, timeout=12) as response:
                    headers = response.headers
                    name = resolve_filename(
                        content_disposition=headers.get("Content-Disposition"),
                        final_url=response.geturl(), original_url=url,
                        content_type=headers.get("Content-Type"))
                    content_range = headers.get("Content-Range", "")
                    length = (content_range.rsplit("/", 1)[-1]
                              if response.status == 206 and "/" in content_range
                              else headers.get("Content-Length", ""))
                    size = int(length) if str(length).isdigit() else 0
            except Exception:
                pass
            self._preview_results.put((token, url, name, size))

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, self._show_preview)

    def _show_preview(self):
        if not self.winfo_exists():
            return
        try:
            token, url, name, size = self._preview_results.get_nowait()
        except queue.Empty:
            self.after(100, self._show_preview)
            return
        if token != self._preview_token or url != self.url.get().strip():
            return
        if name and self.name.get().strip() in ("", self._auto_name):
            self.name.delete(0, "end")
            self.name.insert(0, name)
            self._auto_name = name
        self.preview_size.configure(text=f"Size: {format_size(size)}" if size
                                    else "Size: unknown")
        if self.refresh_capture and self.refresh_capture({
                "url": url, "filename": name, "fileSize": size,
                "tabUrl": self.source.get().strip(),
                "requestHeaders": {}, "manual": True}, True):
            self._claimed_refresh = True

    def _ok(self):
        url = self.url.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showerror(APP_NAME, "Enter a http:// or https:// URL.", parent=self)
            return
        try:
            threads = int(self.threads.get())
            speed = float(self.speed.get() or 0) * 1024
        except ValueError:
            threads, speed = 8, 0
        self.result = {
            "url": url,
            "filename": self.name.get().strip() or None,
            "source_url": self.source.get().strip() or None,
            "threads": threads,
            "queue_name": self.queue.get().strip() or "Default",
            "speed_limit": speed,
            "refresh_claim": self._claimed_refresh,
        }
        self.destroy()


class FileInfoDialog(tk.Toplevel):
    """IDM-style modal shown when the in-page 'Download this video' button is clicked."""

    CATEGORIES = ("General", "Video", "Music", "Compressed", "Programs", "Documents", "Images")

    def __init__(self, master, config: dict, data: dict):
        super().__init__(master)
        self.title("Download File Info")
        style_dialog(self)
        self.resizable(False, False)
        self.result = None
        self.config = config
        self.data = data
        self._size_results: queue.Queue[int] = queue.Queue(maxsize=1)
        self.filename = data.get("filename") or "download.mp4"

        f = ttk.Frame(self, padding=(12, 10))
        f.grid(sticky="ew")

        ttk.Label(f, text="URL").grid(row=0, column=0, sticky="w", pady=2)
        self.url = tk.Entry(f, width=68, bg=ROW_BG, readonlybackground=ROW_BG,
                            fg=FG, insertbackground=FG, relief="flat",
                            highlightthickness=1, highlightbackground=EDGE)
        self.url.grid(row=0, column=1, columnspan=3, sticky="ew", pady=2)
        self.url.insert(0, data.get("url", ""))

        ttk.Label(f, text="Category").grid(row=1, column=0, sticky="w", pady=5)
        self.category = ttk.Combobox(f, values=list(self.CATEGORIES), width=28)
        # Use the category inferred from the saved file-type rules.
        self.category.set(data.get("category") or
                          ("Video" if data.get("source_url") else "General"))
        self.category.grid(row=1, column=1, sticky="w", pady=5)
        self.category.bind("<<ComboboxSelected>>", lambda _: self._update_path())
        ttk.Button(f, text="+", width=3, command=self._add_category).grid(
            row=1, column=2, sticky="w", padx=4)

        self.queue = None
        if config.get("show_queue_panel"):
            ttk.Label(f, text="Queue").grid(row=2, column=0, sticky="w", pady=5)
            self.queue = ttk.Combobox(f, values=data.get("queues") or ["Default"],
                                      width=28, state="readonly")
            self.queue.set(data.get("queue") or "Default")
            self.queue.grid(row=2, column=1, sticky="w", pady=5)
        ttk.Label(f, text="Save As").grid(row=3, column=0, sticky="w", pady=5)
        self.save_as = ttk.Entry(f, width=56)
        self.save_as.grid(row=3, column=1, sticky="ew", pady=5)
        ttk.Button(f, text="...", width=4, command=self._browse).grid(
            row=3, column=2, sticky="w", padx=4)
        self.size_label = ttk.Label(f, text="", foreground=MUTED, width=14, anchor="center")
        self.size_label.grid(row=3, column=3, sticky="w", padx=(10, 0))

        self.remember = tk.BooleanVar(value=False)
        self.remember_btn = tk.Checkbutton(
            f, text="Remember this path for this category", variable=self.remember,
            bg=BG, fg=FG, selectcolor=TOOLBAR_BG, activebackground=BG,
            activeforeground=FG)
        self.remember_btn.grid(row=4, column=0, columnspan=3, sticky="w")
        self.path_hint = ttk.Entry(f, width=48, state="readonly", foreground=MUTED)
        self.path_hint.grid(row=5, column=1, columnspan=2, sticky="w", pady=(2, 8))

        ttk.Label(f, text="Description").grid(row=6, column=0, sticky="w")
        self.description = ttk.Entry(f, width=68)
        self.description.grid(row=6, column=1, columnspan=3, sticky="ew", pady=(2, 8))
        if data.get("description"):
            self.description.insert(0, data["description"])

        buttons = ttk.Frame(f)
        buttons.grid(row=7, column=0, columnspan=4, pady=(6, 0))
        ttk.Button(buttons, text="Download Later", command=lambda: self._finish("later")).pack(
            side="left", padx=(0, 8))
        ttk.Button(buttons, text="Start Download", style="Accent.TButton",
                   command=lambda: self._finish("start")).pack(
            side="left", padx=(0, 8))
        ttk.Button(buttons, text="Cancel", command=lambda: self._finish("cancel")).pack(side="left")

        self._update_path()
        self._probe_size()
        # This modal is triggered by the browser, not by the main window. Do
        # not make it a transient of the main window or raise/focus the main
        # window while positioning it, or the main GUI jumps into the foreground.
        self.center(master)
        self.grab_set()
        dark_titlebar(self)
        # Keep this modal above the browser while the user decides, as XDM does.
        self.after_idle(lambda: show_capture_dialog(self) if self.winfo_exists() else None)

    def center(self, master):
        center_dialog(self, master, activate=False)

    def _folder(self) -> str:
        category = self.category.get()
        saved = (self.config.get("category_paths") or {}) if self.config.get(
            "remember_category", True) else {}
        if category in saved and os.path.isdir(saved[category]):
            return saved[category]
        base = self.config["download_dir"]
        if category in ("General", ""):
            return base
        custom = (self.config.get("categories") or {}).get(category, {})
        folder = custom.get("folder") if isinstance(custom, dict) else None
        target = os.path.abspath(os.path.join(base, folder or category))
        try:
            if os.path.commonpath((os.path.abspath(base), target)) == os.path.abspath(base):
                return target
        except ValueError:
            pass
        return os.path.join(base, category)

    def _update_path(self):
        category = self.category.get()
        self.remember_btn.config(text=f"Remember this path for “{category}” category")
        self.save_as.delete(0, "end")
        self.save_as.insert(0, os.path.join(self._folder(), self.filename))
        self.path_hint.config(state="normal")
        self.path_hint.delete(0, "end")
        self.path_hint.insert(0, self._folder())
        self.path_hint.config(state="readonly")

    def _add_category(self):
        value = simpledialog.askstring("New category", "Category name:", parent=self)
        if value:
            self.category.config(values=tuple(list(self.CATEGORIES) + [value]))
            self.category.set(value)
            self._update_path()

    def _browse(self):
        chosen = filedialog.asksaveasfilename(parent=self, initialdir=self._folder(),
                                              initialfile=self.filename)
        if chosen:
            self.save_as.delete(0, "end")
            self.save_as.insert(0, chosen)

    def _probe_size(self):
        import threading
        import urllib.request
        data = self.data

        def worker():
            size = 0
            headers = {"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"}
            if data.get("referer"):
                headers["Referer"] = data["referer"]
            if data.get("cookies"):
                headers["Cookie"] = data["cookies"]
            try:
                req = urllib.request.Request(data.get("url", ""), headers=headers)
                with urllib.request.urlopen(req, timeout=12) as response:
                    cr = response.headers.get("Content-Range", "")
                    if "/" in cr:
                        size = int(cr.rsplit("/", 1)[-1])
                    else:
                        size = int(response.headers.get("Content-Length", 0))
            except Exception:
                pass
            self._size_results.put(size)

        threading.Thread(target=worker, daemon=True).start()
        self.master.after(100, self._show_probe_size)

    def _show_probe_size(self):
        if not self.winfo_exists():
            return
        try:
            size = self._size_results.get_nowait()
        except queue.Empty:
            self.master.after(100, self._show_probe_size)
        else:
            self.size_label.config(text=format_size(size) if size else "—")

    def _finish(self, action):
        self.result = {
            "action": action,
            "queue": self.queue.get() if self.queue else "Default",
            "url": self.data.get("url"),
            "filename": os.path.basename(self.save_as.get().strip()) or self.filename,
            "dest_path": self.save_as.get().strip(),
            "category": self.category.get(),
            "description": self.description.get().strip(),
            "referer": self.data.get("referer"),
            "source_url": self.data.get("source_url"),
            "cookies": self.data.get("cookies"),
            "remember": bool(self.remember.get()),
        }
        self.destroy()


class DuplicateDialog(tk.Toplevel):
    """XDM-style duplicate confirmation with details and three choices."""

    def __init__(self, master, filename: str, existing, same_url: bool):
        super().__init__(master)
        self.withdraw()
        self.title("Download already exists")
        style_dialog(self)
        self.resizable(False, False)
        self.result = None
        f = ttk.Frame(self, padding=14)
        f.grid(sticky="ew")
        kind = "This exact link is already in the list." if same_url else \
               "A download with the same name already exists."
        ttk.Label(f, text=kind, foreground=FG, wraplength=380).grid(
            row=0, column=0, columnspan=2, sticky="w")
        rows = [("Name", existing.filename), ("Size", format_size(existing.total_size)),
                ("Source", existing.source_url or existing.url)]
        for i, (label, value) in enumerate(rows, 1):
            ttk.Label(f, text=label + ":", foreground=MUTED).grid(row=i, column=0, sticky="w")
            ttk.Label(f, text=str(value)[:80], wraplength=300).grid(row=i, column=1, sticky="w")
        buttons = ttk.Frame(f)
        buttons.grid(row=4, column=0, columnspan=2, pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(buttons, text="Use numbered name",
                   command=lambda: self.finish("duplicate")).pack(side="right", padx=4)
        ttk.Button(buttons, text="Overwrite",
                   style="Accent.TButton",
                   command=lambda: self.finish("overwrite")).pack(side="right")
        self.transient(master)
        self.grab_set()
        center_dialog(self, master)

    def finish(self, result):
        self.result = result
        self.destroy()


class FilePropertiesDialog(tk.Toplevel):
    """File details, source page, and editable description for one download."""

    def __init__(self, master, app: "App", task):
        super().__init__(master)
        self.withdraw()
        self.app = app
        self.task = task
        self.title("File Properties")
        style_dialog(self)
        self.resizable(False, False)

        body = tk.Frame(self, bg=BG, padx=18, pady=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=task.filename, font="MyDMTitleFont",
                  wraplength=520).grid(row=0, column=0, columnspan=3,
                                       sticky="w", pady=(0, 12))
        ttk.Separator(body).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 10))
        body.columnconfigure(1, weight=1)

        def field(row: int, label: str, value: str):
            ttk.Label(body, text=label, foreground=MUTED, width=12).grid(
                row=row, column=0, sticky="w", pady=4)
            entry = ttk.Entry(body, width=58)
            entry.insert(0, value)
            entry.configure(state="readonly")
            entry.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)
            return entry

        ext = os.path.splitext(task.filename)[1].lstrip(".")
        field(2, "Type:", f"{ext.upper()} File" if ext else "File")
        field(3, "Status:", task.status.capitalize())
        size = getattr(task, "total_size", getattr(task, "size", 0)) or 0
        field(4, "Size:", f"{format_size(size)} ({size:,} bytes)" if size else "Unknown")

        ttk.Label(body, text="Save To:", foreground=MUTED).grid(
            row=5, column=0, sticky="w", pady=4)
        self.path = ttk.Entry(body, width=49)
        self.path.insert(0, task.final_path or os.path.join(task.dest_dir, task.filename))
        self.path.configure(state="readonly")
        self.path.grid(row=5, column=1, sticky="ew", pady=4)
        ttk.Button(body, text="Move", command=self._move,
                   state="normal" if task.status in
                   ("queued", "paused", "error", "canceled", "completed")
                   else "disabled").grid(
                       row=5, column=2, sticky="e", padx=(8, 0))
        field(6, "Address:", task.url)

        ttk.Label(body, text="Description:", foreground=MUTED).grid(
            row=7, column=0, sticky="w", pady=4)
        self.description = ttk.Entry(body, width=58)
        self.description.insert(0, task.description)
        self.description.grid(row=7, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Separator(body).grid(row=8, column=0, columnspan=3, sticky="ew",
                                 pady=(12, 10))
        ttk.Label(body, text="The web page from which this file was obtained:",
                  foreground=MUTED).grid(row=9, column=0, columnspan=3, sticky="w")
        source = task.source_url or ""
        source_label = tk.Label(body, text=source or "Not recorded",
                                bg=BG, fg=BLUE if source else MUTED,
                                cursor="hand2" if source else "arrow",
                                font="MyDMLinkFont" if source else "TkDefaultFont",
                                justify="left", anchor="w", wraplength=540)
        source_label.grid(row=10, column=0, columnspan=3, sticky="w", pady=(5, 10))
        if source.startswith(("https://", "http://")):
            source_label.bind("<Button-1>", lambda _: app._open(source))
        referer = next((value for key, value in task.headers.items()
                        if key.lower() == "referer"), "")
        field(11, "Referer:", referer)
        ttk.Separator(body).grid(row=12, column=0, columnspan=3, sticky="ew",
                                 pady=(12, 10))
        buttons = tk.Frame(body, bg=BG)
        buttons.grid(row=13, column=0, columnspan=3, sticky="e")
        ttk.Button(buttons, text="Open", command=self._open_file,
                   state="normal" if task.status == "completed" else "disabled").pack(
                       side="left", padx=(0, 8))
        ttk.Button(buttons, text="OK", command=self._save).pack(side="left")
        self.protocol("WM_DELETE_WINDOW", self._save)
        self.transient(master)
        center_dialog(self, master)
        self.grab_set()
        self.lift()
        self.focus_set()

    def _move(self):
        if self.app._move_rename(self.task.id, parent=self):
            self.path.configure(state="normal")
            self.path.delete(0, "end")
            self.path.insert(0, self.task.final_path)
            self.path.configure(state="readonly")

    def _open_file(self):
        if self.app.open_file(self.task.id):
            self._save()

    def _save(self):
        value = self.description.get().strip()
        if value != self.task.description:
            self.task.description = value
            self.task._persist_job()
        self.destroy()


class RefreshWaitingWindow(tk.Toplevel):
    """Small non-modal status window while the extension captures a new link."""

    def __init__(self, master, app: "App", task):
        super().__init__(master)
        self.title("Waiting for new data")
        style_dialog(self)
        self.resizable(False, False)
        panel = ttk.Frame(self, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Waiting for a new address to resume the file:").pack(
            anchor="w")
        ttk.Label(panel, text=task.filename, font="MyDMTitleFont").pack(
            anchor="w", pady=(3, 12))
        ttk.Button(panel, text="Stop waiting", command=app._stop_refresh_wait).pack()
        self.protocol("WM_DELETE_WINDOW", app._stop_refresh_wait)
        center_dialog(self, master)


class DownloadCompleteWindow(tk.Toplevel):
    """Always-on-top completion notification that never steals focus."""

    def __init__(self, master, app: "App", data: dict):
        super().__init__(master)
        self.withdraw()
        self.app = app
        self.task_id = data["id"]
        self.data = data
        self.attributes('-topmost', True)
        self.title("Download complete")
        style_dialog(self)
        self.resizable(False, False)
        panel = tk.Frame(self, bg=HEADER_BG, padx=20, pady=18)
        panel.pack(fill="both")
        heading = tk.Frame(panel, bg=HEADER_BG)
        heading.pack(fill="x")
        tk.Label(heading, text="✓", fg=ACCENT, bg=HEADER_BG,
                 font="MyDMHugeFont").pack(side="left", padx=(0, 12))
        tk.Label(heading, text="Download complete", fg=FG, bg=HEADER_BG,
                 font="MyDMLargeFont").pack(side="left")
        tk.Label(panel, text=data["filename"], fg=FG, bg=HEADER_BG,
                 font="MyDMTitleFont", anchor="w",
                 wraplength=420, justify="left").pack(fill="x", pady=(14, 4))
        tk.Label(panel, text=f"{format_size(data['size'])}   ·   {data['category']}",
                  fg=MUTED, bg=HEADER_BG, font="TkDefaultFont",
                 anchor="w").pack(fill="x")
        if data.get("path"):
            tk.Label(panel, text=data["path"], fg=MUTED, bg=HEADER_BG,
                      font="TkDefaultFont", anchor="w", justify="left",
                     wraplength=420).pack(fill="x", pady=(8, 0))
        tk.Frame(panel, bg=EDGE, height=1).pack(fill="x", pady=(18, 14))
        buttons = tk.Frame(panel, bg=HEADER_BG)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Open file", style="Accent.TButton",
                   command=lambda: self._act(self.app.open_file)).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Open folder",
                   command=lambda: self._act(self.app.open_folder)).pack(side="left")
        if data.get("checksum_result"):
            ttk.Button(buttons, text="Verify checksum",
                       command=self._verify).pack(side="right")
        ttk.Button(panel, text="Don't show again",
                   command=self._dont_show).pack(anchor="e", pady=(12, 0))
        self.update_idletasks()
        left, top, right, bottom = monitor_work_area(self, master)
        margin, inset = app._px(12), app._px(20)
        x = max(left + margin, min(right - self.winfo_reqwidth() - margin,
                                    master.winfo_rootx() + master.winfo_width()
                                    - self.winfo_reqwidth() - inset))
        y = max(top + margin, min(bottom - self.winfo_reqheight() - margin,
                                   master.winfo_rooty() + master.winfo_height()
                                   - self.winfo_reqheight() - inset))
        self.geometry(f"+{x}+{y}")
        dark_titlebar(self)
        self.deiconify()
        self._auto_close_after = self.after(8000, self._auto_close)

    def destroy(self):
        pending = getattr(self, "_auto_close_after", None)
        if pending:
            try:
                self.after_cancel(pending)
            except tk.TclError:
                pass
            self._auto_close_after = None
        super().destroy()

    def _auto_close(self):
        """Dismiss the completion notice after a short, readable interval."""
        try:
            if self.winfo_exists():
                self.destroy()
        except tk.TclError:
            pass

    def _act(self, command):
        # Use the completed job's output path, not whichever row is selected
        # by the time the notification is clicked.
        if command(self.task_id, path=self.data.get("path")):
            self.destroy()

    def _verify(self):
        messagebox.showinfo("Checksum", f"Verified: {self.data['checksum_result']}",
                            parent=self)
        self.destroy()

    def _dont_show(self):
        self.app.config["show_completion_notification"] = False
        save_config(self.app.config)
        self.destroy()


class DownloadProgressDialog(tk.Toplevel):
    """IDM-style live progress window shown when a download starts/resumes."""

    def __init__(self, master, app: "App", task_id: str):
        super().__init__(master)
        self.withdraw()
        self.app = app
        self.task_id = task_id
        self.title("Download status")
        style_dialog(self)
        self.geometry(f"{app._px(720)}x{app._px(520)}")
        self.minsize(app._px(480), app._px(260))
        self._shown = {}
        self._details = True
        self._last_rate = ""
        self._last_eta = ""
        self._slots: ConnectionSlots | None = None
        self._shown_slots: tuple = ()
        self._slot_rows: list[str] = []

        tabs = ttk.Frame(self)
        tabs.pack(fill="x", padx=10, pady=(8, 4))
        self.tab_names = ("Download status", "Speed Limiter", "Options on completion")
        self.tab_buttons = []
        for i, name in enumerate(self.tab_names):
            btn = ttk.Button(tabs, text=name,
                             command=lambda n=name: self._select_tab(n))
            btn.pack(side="left", padx=(0, 4))
            self.tab_buttons.append((name, btn))

        box = ttk.LabelFrame(self, padding=(8, 6))
        box.pack(fill="x", padx=10, pady=4)
        self.url_var = tk.StringVar()
        tk.Entry(box, textvariable=self.url_var, state="readonly", width=78,
                 bg=HEADER_BG, readonlybackground=HEADER_BG, fg=FG,
                 insertbackground=FG, relief="flat",
                 highlightthickness=1, highlightbackground=EDGE).grid(
                     row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        box.columnconfigure(1, weight=1)
        self.status_var = tk.StringVar(value="Queued...")
        self.size_var = tk.StringVar()
        self.done_var = tk.StringVar()
        self.rate_var = tk.StringVar()
        self.eta_var = tk.StringVar()
        self.resume_var = tk.StringVar()
        rows = [
            ("Status", self.status_var), ("File size", self.size_var),
            ("Downloaded", self.done_var), ("Transfer rate", self.rate_var),
            ("Time left", self.eta_var), ("Resume capability", self.resume_var),
        ]
        for i, (label, var) in enumerate(rows, start=1):
            ttk.Label(box, text=label + "  ", foreground=MUTED).grid(row=i, column=0, sticky="w")
            tk.Label(box, textvariable=var, bg=BG, fg=FG, anchor="w",
                     width=64).grid(row=i, column=1, sticky="w")

        self.progress = ttk.Progressbar(self, mode="determinate", maximum=100,
                                        style="Blue.Horizontal.TProgressbar")
        self.progress.pack(fill="x", padx=10, pady=8)

        actions = ttk.Frame(self)
        actions.pack(fill="x", padx=10, pady=(0, 6))
        self.details_btn = ttk.Button(actions, text="<< Hide details",
                                      command=self.toggle_details)
        self.details_btn.pack(side="left")
        # Pack Cancel first so the visual order becomes Pause | Cancel.
        ttk.Button(actions, text="Cancel", command=self.cancel).pack(side="right")
        self.pause_btn = ttk.Button(actions, text="Pause", command=self.toggle_pause)
        self.pause_btn.pack(side="right", padx=(0, 6))

        self.details = ttk.Frame(self)
        self.details.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.threads_label = ttk.Label(
            self.details, text="Start positions and download progress by connections",
            foreground=MUTED)
        self.threads_label.pack(anchor="w", pady=(2, 4))
        self.seg_canvas = tk.Canvas(self.details, height=16, bg=HEADER_BG,
                                    highlightthickness=1, highlightbackground=EDGE)
        self.seg_canvas.pack(fill="x", pady=(0, 6))
        cols = ("n", "done", "info")
        self.seg_tree = ttk.Treeview(self.details, columns=cols, show="headings", height=7)
        for col, text, width in (("n", "N.", 40), ("done", "Downloaded", 110),
                                 ("info", "Info", 420)):
            self.seg_tree.heading(col, text=text)
            self.seg_tree.column(col, width=width, anchor="w")
        self.seg_tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(self.details, orient="vertical", command=self.seg_tree.yview)
        self.seg_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.protocol("WM_DELETE_WINDOW", self.withdraw)
        center_dialog(self, master)

    def _select_tab(self, name):
        if name == "Speed Limiter":
            messagebox.showinfo("Speed Limiter", "Use the Speed limit field in Add URL / Settings.",
                                parent=self)
        elif name == "Options on completion":
            messagebox.showinfo("Options on completion", "No post-download action is configured.",
                                parent=self)

    def _set_window_size(self, width: int, height: int):
        """Resize while keeping the window's current top-left position."""
        x, y = self.winfo_x(), self.winfo_y()
        self.geometry(f"{max(1, width)}x{max(1, height)}+{x}+{y}")

    def toggle_details(self):
        self._details = not self._details
        if self._details:
            self.details.pack(fill="both", expand=True, padx=10, pady=(0, 8))
            self.details_btn.config(text="<< Hide details")
            self._set_window_size(self.app._px(720), self.app._px(520))
        else:
            self.details.pack_forget()
            self.details_btn.config(text="Show details >>")
            self._set_window_size(self.app._px(540), self.app._px(300))
        self.update_idletasks()

    def toggle_pause(self):
        task = self.app.engine.get_task(self.task_id)
        if not task:
            return
        if task.status == "completed":
            return
        if task.status == "paused":
            self.app._resumed_for_error.add(task.id)
            task.resume()
            self.pause_btn.config(text="Pause")
        else:
            task.pause()
            self.pause_btn.config(text="Start")

    def cancel(self):
        # IDM-style: "Cancel" stops the transfer at its current offset and
        # closes this window, but keeps the job resumable.
        task = self.app.engine.get_task(self.task_id)
        if task and task.status in ("queued", "downloading"):
            task.pause()
        self.app._close_progress_dialog(self.task_id, self)

    def _set(self, var: tk.StringVar, value: str) -> None:
        """Only write when changed — avoids flicker/redraw."""
        if var.get() != value:
            var.set(value)

    def update_from(self, data: dict) -> None:
        if not self.winfo_exists():
            return
        pct_value = data["progress"] * 100
        pct = f"{pct_value:.2f}%"
        filename = data["filename"]
        title = f"{pct}% {filename}"
        if self.title() != title:
            self.title(title)
        self._set(self.url_var, data["url"])
        status_text = {
            "queued": "Queued...", "downloading": "Receiving data...",
            "completed": "Complete", "error": "Error", "canceled": "Canceled",
        }.get(data["status"], data["status"])
        if data["status"] == "downloading":
            status_text += f" ({pct})"
        elif data["status"] == "paused":
            status_text = pct
        self._set(self.status_var, status_text)
        self._set(self.size_var, format_size(data["size"]) if data["size"] else "—")
        downloaded = format_size(data["downloaded"])
        self._set(self.done_var, f"{downloaded}  ({pct})")
        # Hold the last meaningful rate/ETA while a transfer is stalled.
        if data["speed"] > 0 or data["status"] not in ("downloading", "paused"):
            self._last_rate = format_speed(data["speed"]) if data["speed"] else "—"
        self._set(self.rate_var, self._last_rate or "—")
        if data["status"] == "downloading":
            candidate = format_eta(data["eta"])
            if candidate and candidate != "0 sec":
                self._last_eta = candidate
            self._set(self.eta_var, self._last_eta or "0 sec")
        elif data["status"] == "paused":
            self._set(self.eta_var, self._last_eta or "")
        else:
            self._set(self.eta_var, "")   # clear on completion
        self._set(self.resume_var, "Yes" if data["ranges"] else "No")
        if abs(float(self.progress["value"]) - pct_value) > 0.01:
            self.progress["value"] = pct_value
        button_text = "Start" if data["status"] == "paused" else "Pause"
        if self.pause_btn.cget("text") != button_text:
            self.pause_btn.config(text=button_text)
        self.pause_btn.config(state="normal" if data["status"] in ("paused", "downloading")
                              else "disabled")
        count = max(1, data["threads"])
        label = f"Start positions and download progress by connections  ({count} threads)"
        if self.threads_label.cget("text") != label:
            self.threads_label.config(text=label)
        self._update_segments(data.get("segments") or [], data["status"],
                              data["threads"], data["size"])
        if data["status"] == "completed":
            # Close as soon as the finished state is rendered.  The helper is
            # idempotent, so the refresh loop cannot double-destroy it.
            self.app.root.after_idle(
                lambda: self.app._close_progress_dialog(self.task_id, self))

    def _update_segments(self, segments: list[dict], task_status: str,
                         threads: int, total: int) -> None:
        """One rounded bar filled at absolute byte offsets + fixed connection slots."""
        canvas = self.seg_canvas
        canvas.delete("all")
        width = max(10, canvas.winfo_width())
        height = 16
        middle = height / 2
        canvas.create_line(1, middle, width - 1, middle, width=height - 4,
                           fill=EDGE, capstyle="round")
        for x0, x1, status in segment_spans(segments, total, width - 2):
            color = ACCENT if status == "done" else (
                BLUE if status == "active" else "#6787b1")
            canvas.create_rectangle(x0 + 1, 2, x1 + 1, height - 2,
                                    fill=color, outline="")

        # Fixed N slots; a finished/failed piece keeps its slot until a new
        # piece takes it over, accumulating bytes across pieces (XDM style).
        if self._slots is None or self._slots.count != max(1, threads):
            self._slots = ConnectionSlots(threads)
        rows = self._slots.update(segments)
        snapshot = (task_status, tuple(rows))
        if snapshot == self._shown_slots:
            return
        self._shown_slots = snapshot
        while len(self._slot_rows) > len(rows):
            self.seg_tree.delete(self._slot_rows.pop())
        while len(self._slot_rows) < len(rows):
            self._slot_rows.append(self.seg_tree.insert("", "end"))
        for i, (amount, status) in enumerate(rows, 1):
            if task_status == "paused":
                info = "Disconnected"
            elif status == "active":
                info = "Receiving data..."
            elif status == "pending":
                info = "Connecting..."
            elif status == "done":
                info = "Complete"
            elif status == "idle":
                info = "Idle"
            else:
                info = "Error"
            values = (str(i), format_size(amount), info)
            if tuple(self.seg_tree.item(self._slot_rows[i - 1], "values")) != values:
                self.seg_tree.item(self._slot_rows[i - 1], values=values)


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, config: dict):
        super().__init__(master)
        self.withdraw()
        self.title("Options")
        style_dialog(self)
        self.resizable(False, False)
        self.result = None
        f = ttk.Frame(self, padding=14)
        f.grid(sticky="ew")
        ttk.Label(f, text="Download folder:").grid(row=0, column=0, sticky="w")
        self.folder = ttk.Entry(f, width=46)
        self.folder.insert(0, config["download_dir"])
        self.folder.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Button(f, text="Browse…", command=self._browse).grid(row=1, column=2, padx=6)
        ttk.Label(f, text="Chunk temp folder:").grid(row=2, column=0, sticky="w")
        self.temp_folder = ttk.Entry(f, width=46)
        self.temp_folder.insert(0, config.get("temp_dir", DEFAULT_TEMP_DIR))
        self.temp_folder.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Button(f, text="Browse…", command=self._browse_temp).grid(row=3, column=2, padx=6)
        ttk.Label(f, text="Default threads:").grid(row=4, column=0, sticky="w")
        self.threads = ttk.Spinbox(f, from_=1, to=32, width=6)
        self.threads.set(str(config["threads"]))
        self.threads.grid(row=4, column=1, sticky="w", pady=(2, 8))
        ttk.Label(f, text="Global speed limit (KB/s):").grid(row=5, column=0, sticky="w")
        self.speed = ttk.Entry(f, width=10)
        self.speed.insert(0, str(config.get("global_speed", 0) // 1024))
        self.speed.grid(row=5, column=1, sticky="w")
        ttk.Label(f, text="IPC port (restart to apply):").grid(row=6, column=0, sticky="w")
        self.port = ttk.Spinbox(f, from_=1024, to=65535, width=8)
        self.port.set(str(config["port"]))
        self.port.grid(row=6, column=1, sticky="w")
        b = ttk.Frame(f)
        b.grid(row=7, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(b, text="Save", style="Accent.TButton",
                   command=self._ok).pack(side="right")
        center_dialog(self, master)

    def _browse(self):
        folder = filedialog.askdirectory(parent=self)
        if folder:
            self.folder.delete(0, "end")
            self.folder.insert(0, folder)

    def _browse_temp(self):
        folder = filedialog.askdirectory(parent=self)
        if folder:
            self.temp_folder.delete(0, "end")
            self.temp_folder.insert(0, folder)

    def _ok(self):
        try:
            threads = int(self.threads.get())
            port = int(self.port.get())
            speed = float(self.speed.get() or 0) * 1024
        except ValueError:
            threads, port, speed = 8, 20260, 0
        self.result = {"download_dir": self.folder.get().strip(),
                       "temp_dir": self.temp_folder.get().strip(), "threads": threads,
                       "port": port, "global_speed": speed}
        self.destroy()


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.config = load_config()
        self.theme_mode = (self.config.get("theme") if
                           self.config.get("theme") in THEMES else "dark")
        self._apply_theme_palette()
        self.engine = DownloadEngine(
            dest_dir=self.config["download_dir"], threads=self.config["threads"],
            max_concurrent=self.config["max_concurrent"],
            global_speed_limit=self.config["global_speed"],
            temp_dir=self.config["temp_dir"],
            queue_limits=self.config.get("queues") or None,
            site_logins=self.config.get("site_logins"),
            host_threads=self.config.get("host_threads"),
            ignore_last_modified=self.config.get("ignore_last_modified", False),
            use_server_date=self.config.get("server_file_date", False),
        )
        configure_proxy(self.config.get("proxy_url", ""),
                        self.config.get("proxy_bypass", ""))
        self._apply_categories()
        self._speed_limiter_on = self.config.get(
            "speed_limiter_on", self.config.get("global_speed", 0) > 0)
        if not self._speed_limiter_on:
            self.engine.set_global_speed(0)
        self._file_info_queue: queue.Queue[dict] = queue.Queue()
        self._progress_dialogs: dict[str, DownloadProgressDialog] = {}
        self._refresh_wait: RefreshWait | None = None
        self._refresh_window: RefreshWaitingWindow | None = None
        self._resumed_for_error: set[str] = set()
        self._error_shown: set[str] = set()
        self._row_cache: dict[str, tuple] = {}
        self._held: dict[str, dict] = {}   # last good rate/ETA while a worker stalls
        self.ipc = IPCServer(
            self.engine, port=self.config["port"],
            on_file_info=lambda data: self._file_info_queue.put(data),
            on_capture=self._offer_refresh_capture,
            config=self.config,
        )
        self._ipc_ok = self.ipc.start()
        self._rows: dict[str, str] = {}
        self._attached: set[str] = set()
        self._selected: str | None = None
        self._filter = "All Downloads"
        self._active_queue = self.config.get("selected_queue") or "Default"
        self._double_click_action = self.config.get("double_click_action", "properties")
        self._details_visible = bool(self.config.get("show_details", False))
        self._find_term = ""
        self._find_index = 0
        self._drop_target = None
        self._last_status: dict[str, str] = {}
        self._icons: dict[str, tk.PhotoImage] = {}
        self._shell_icons: dict[str, tk.PhotoImage] = {}
        self._row_icons: dict[str, object] = {}
        self._toolbar_images: dict[tuple, tuple] = {}
        self._syncing_selection = False
        self._rebuilding_queue_nodes = False
        self._queue_node_tick = 0
        self._geometry_after = None
        self._width_after = None
        self._resize_start = None
        self._row_lines: list[tk.Frame] = []
        self._row_lines_after = None
        self._save_warning_shown = False
        self._tray = TrayIcon()
        self._tray_hidden_windows = []
        self._refresh_after = None
        # Existing completed downloads should not notify again on every launch.
        self._completion_shown: set[str] = {
            task["id"] for task in self.engine.list_tasks() if task["status"] == "completed"
        }

        self._dpi = monitor_dpi(root)
        self._scale = self._dpi / 96
        root.tk.call("tk", "scaling", self._dpi / 72)
        self._load_category_icons()
        root.title(f"{APP_NAME} Beta")
        left, top, right, bottom = monitor_work_area(root)
        width = max(self._px(620), min(self._px(875), right - left - self._px(40)))
        height = max(self._px(330), min(self._px(465), bottom - top - self._px(80)))
        default_geometry = (
            f"{width}x{height}+{left + (right - left - width) // 2}"
            f"+{top + (bottom - top - height) // 2}")
        saved_geometry = str(self.config.get("window_geometry") or "")
        root.geometry(saved_geometry or default_geometry)
        root.minsize(self._px(620), self._px(330))
        root.configure(bg=BG)
        self._style()
        self._build_ui()
        self._apply_columns()
        self._apply_toolbar_size()
        if not self.config.get("show_categories", True):
            self.sidebar.pack_forget()
        if self._details_visible:
            self.detail.pack(fill="x", side="bottom", padx=2, pady=2)
        root.bind("<Configure>", self._monitor_dpi, add="+")
        root.bind("<Configure>", self._on_root_configure, add="+")
        dark_titlebar(root)
        root.protocol("WM_DELETE_WINDOW", self.minimize_to_tray)
        self._tray.start()
        write_start_marker(APP_VERSION)
        self._refresh_after = root.after(300, self.refresh)
        if globals().get("CONFIG_LOAD_ERROR"):
            root.after(250, lambda: messagebox.showwarning(
                APP_NAME, "Settings could not be read; defaults are in use. "
                "A copy of the unreadable config was saved beside config.json.\n\n"
                + CONFIG_LOAD_ERROR, parent=root))
        if not self._ipc_ok:
            root.after(400, lambda: messagebox.showwarning(
                APP_NAME, f"Port {self.config['port']} is in use. Browser capture may be "
                           "connected to another instance."))

    def _apply_categories(self):
        """Rebuild routing rules from saved category properties."""
        custom = self.config.get("categories") or {}
        def safe_folder(folder, fallback):
            folder = str(folder or fallback)
            base = os.path.abspath(self.config["download_dir"])
            target = os.path.abspath(os.path.join(base, folder))
            try:
                return folder if os.path.commonpath((base, target)) == base else fallback
            except ValueError:
                return fallback

        rules = []
        for default in DEFAULT_RULES:
            name = "Compressed" if default["name"] == "Archives" else default["name"]
            data = custom.get(name, {})
            if not isinstance(data, dict):
                data = {}
            rules.append({**default, "name": name,
                          "folder": safe_folder(data.get("folder"), default["folder"]),
                          "extensions": data.get("extensions", default["extensions"])})
        for name, data in custom.items():
            if name not in {rule["name"] for rule in rules} and isinstance(data, dict):
                rules.append({"name": name, "folder": safe_folder(data.get("folder"), name),
                              "extensions": data.get("extensions") or ""})
        self.engine.category_router.rules = rules
        for rule in rules:
            if rule["name"] in {"Compressed", "Video", "Documents", "Music",
                                "Programs", "Images"}:
                os.makedirs(os.path.join(self.config["download_dir"], rule["folder"]),
                            exist_ok=True)

    def _category_names(self) -> list[str]:
        custom = self.config.get("categories") or {}
        return list(custom) if custom else [
            "Compressed", "Documents", "Music", "Programs", "Video"]

    def _px(self, value: int) -> int:
        return round(value * self._scale)

    def _icon_px(self) -> int:
        """Snap to Windows icon metrics: 16px at 100%, 20px at 125%, 24px at 150%."""
        return max(16, round(4 * self._scale) * 4)

    def _toolbar_icons(self, glyph: str, color: str, size: int):
        key = (glyph, color, size, HEADER_BG)
        if key not in self._toolbar_images:
            enabled = tk.PhotoImage(
                data=base64.b64encode(render_toolbar_icon_png(
                    glyph, color, size, HEADER_BG)),
                format="png")
            disabled = tk.PhotoImage(
                data=base64.b64encode(render_toolbar_icon_png(
                    glyph, DISABLED_FG, size, HEADER_BG)),
                format="png")
            self._toolbar_images[key] = (enabled, disabled)
        return self._toolbar_images[key]

    def _load_category_icons(self):
        size = self._icon_px()
        icon_dir = resource_path(os.path.join("app", "icons"))
        if size == 16:
            self._icons = {
                name: tk.PhotoImage(file=os.path.join(icon_dir, name + ".png"))
                for name in PALETTE
            }
        else:
            self._icons = {
                name: tk.PhotoImage(data=base64.b64encode(make_icon(name, size)),
                                    format="png")
                for name in PALETTE
            }
        if hasattr(self, "cat_tree"):
            for key, category in self._category_icons.items():
                self.cat_tree.item(key, image=self._icons[category])

    def _monitor_dpi(self, event):
        if event.widget is not self.root:
            return
        dpi = windows_dpi(self.root)
        if dpi == self._dpi:
            return
        old_scale = self._scale
        self._dpi, self._scale = dpi, dpi / 96
        self.root.tk.call("tk", "scaling", dpi / 72)
        self._style()
        self.root.minsize(self._px(620), self._px(330))
        self.menu_bar.configure(height=self._px(22))
        self.toolbar.configure(height=self._px(60))
        for cell in self._toolbar_cells:
            cell.configure(width=self._px(70), height=self._px(54))
            canvas = cell.icon_canvas
            canvas.pack_configure(pady=(self._px(3), 0))
            if not render_toolbar_icon_png:  # canvas fallback
                ratio = self._scale / old_scale
                canvas.scale("all", 0, 0, ratio, ratio)
                for item in canvas.find_all():
                    canvas.itemconfigure(
                        item, width=float(canvas.itemcget(item, "width")) * ratio)
        self._apply_toolbar_size()
        self.sidebar.configure(width=self._px(172))
        self._load_category_icons()
        self.tree.column("#0", width=round(self.tree.column("#0", "width") *
                                            self._scale / old_scale),
                         minwidth=self._px(NAME_MIN_WIDTH))
        for col in HEADINGS:
            if col != "id":
                self.tree.column(col, width=round(self.tree.column(col, "width") *
                                                  self._scale / old_scale),
                                 minwidth=self._px(35))
        self._shell_icons.clear()
        self._row_icons.clear()
        self._row_cache.clear()
        self._refresh_once()
        self._layout_columns()

    def _apply_theme_palette(self):
        """Keep legacy module-level Tk colors aligned with the active palette."""
        palette = THEMES[self.theme_mode]
        for key in ("BG", "HEADER_BG", "ROW_BG", "ROW_ODD", "TOOLBAR_BG",
                    "HOVER_BG", "EDGE", "FG", "MUTED", "DISABLED_FG",
                    "ACCENT", "BLUE", "SELECTED"):
            globals()[key] = palette[key]
            if hasattr(dialogs, key):
                setattr(dialogs, key, palette[key])
        ui_theme.ACTIVE_MODE = self.theme_mode

    def _set_theme(self, mode: str):
        if mode not in THEMES or mode == self.theme_mode:
            return
        previous = THEMES[self.theme_mode]
        self.theme_mode = mode
        self.config["theme"] = mode
        self._apply_theme_palette()
        current = THEMES[mode]
        colors = {previous[key].lower(): current[key]
                  for key in current if key != "ICON_COLORS"}
        self._style()

        def recolor(widget):
            for option in ("background", "foreground", "fieldbackground",
                           "activebackground", "activeforeground", "highlightbackground",
                           "readonlybackground", "insertbackground",
                           "disabledforeground", "troughcolor"):
                try:
                    value = str(widget.cget(option)).lower()
                    if value in colors:
                        widget.configure(**{option: colors[value]})
                except (tk.TclError, KeyError):
                    pass
            for child in widget.winfo_children():
                recolor(child)

        recolor(self.root)
        self.tree.tag_configure("odd", background=ROW_ODD)
        self.tree.tag_configure("even", background=ROW_BG)
        self.cat_tree.tag_configure("queue_running", foreground=ACCENT)
        self.cat_tree.tag_configure("queue_stopped", foreground=MUTED)
        for dialog in self.root.winfo_children():
            if isinstance(dialog, tk.Toplevel):
                dark_titlebar(dialog)
            if hasattr(dialog, "queue_tree") and hasattr(dialog, "files_tree"):
                dialog.queue_tree.tag_configure("running", foreground=ACCENT)
                dialog.queue_tree.tag_configure("stopped", foreground=MUTED)
                dialog.files_tree.tag_configure("drop", background=SELECTED)
        for line in self._row_lines:
            line.configure(bg=EDGE)
        self._build_toolbar_buttons()
        dark_titlebar(self.root)
        self._refresh_once()
        self._save_config()

    def _style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        default = tkfont.nametofont("TkDefaultFont")
        # IDM's live SysListView32/TreeView font is Tahoma -13px at 120 DPI
        # (8 points); Windows' general message font is larger on this machine.
        saved_font = self.config.get("ui_font")
        if saved_font:
            family, size = saved_font["family"], saved_font["size"]
        elif sys.platform == "win32":
            family, size = "Tahoma", 8
        else:
            family, size = (system_ui_font() or
                            (default.actual("family"), default.actual("size")))
        if not hasattr(self, "_ui_fonts"):
            self._ui_fonts = {}
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family=family, size=size)
            except tk.TclError:
                pass
        for name, font_size, weight, underline in (
            ("MyDMBoldFont", size, "bold", 0),
            ("MyDMTitleFont", size + 2, "bold", 0),
            ("MyDMLargeFont", size + 5, "bold", 0),
            ("MyDMHugeFont", size + 12, "bold", 0),
            ("MyDMLinkFont", size, "normal", 1),
        ):
            if name in tkfont.names():
                font = tkfont.nametofont(name)
                font.configure(family=family, size=font_size, weight=weight,
                               underline=underline)
            else:
                font = tkfont.Font(name=name, family=family, size=font_size,
                                   weight=weight, underline=underline)
            self._ui_fonts[name] = font
        style.configure(".", background=BG, foreground=FG, fieldbackground=TOOLBAR_BG,
                         borderwidth=0, font="TkDefaultFont")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("TLabelFrame", background=BG, bordercolor=EDGE, relief="solid")
        style.configure("TLabelFrame.Label", background=BG, foreground=MUTED,
                         font="MyDMBoldFont")
        style.configure("TButton", background=TOOLBAR_BG, foreground=FG,
                         bordercolor=EDGE, lightcolor=TOOLBAR_BG,
                         darkcolor=TOOLBAR_BG, relief="flat", padding=(8, 5))
        style.map("TButton",
                   background=[("disabled", HEADER_BG), ("pressed", SELECTED),
                               ("active", HOVER_BG)],
                   foreground=[("disabled", DISABLED_FG), ("active", FG)])
        style.configure("Accent.TButton", background=BLUE, foreground="#ffffff",
                         bordercolor=BLUE, lightcolor=BLUE, darkcolor=BLUE,
                         padding=(10, 5),
                         font="MyDMBoldFont")
        style.map("Accent.TButton",
                   background=[("disabled", HEADER_BG), ("pressed", SELECTED),
                               ("active", BLUE)],
                   foreground=[("disabled", DISABLED_FG), ("active", "#ffffff")],
                   bordercolor=[("disabled", EDGE)])
        style.configure("TEntry", fieldbackground=ROW_BG, foreground=FG,
                        insertcolor=FG, bordercolor=EDGE, lightcolor=EDGE,
                        darkcolor=EDGE, padding=5)
        style.map("TEntry",
                   fieldbackground=[("readonly", ROW_BG), ("disabled", HEADER_BG)],
                   bordercolor=[("focus", BLUE)])
        style.configure("Scheduler.TSpinbox", fieldbackground=ROW_BG,
                        foreground=FG, background=TOOLBAR_BG, arrowcolor=FG,
                        arrowsize=15, padding=(5, 4))
        style.map("Scheduler.TSpinbox", background=[("active", HOVER_BG)])
        style.configure("TCombobox", fieldbackground=ROW_BG, background=TOOLBAR_BG,
                        foreground=FG, arrowcolor=FG, bordercolor=EDGE,
                        lightcolor=TOOLBAR_BG, darkcolor=TOOLBAR_BG, padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", ROW_BG)],
                   background=[("active", HOVER_BG)],
                   foreground=[("readonly", FG)])
        # Keep checkbox/radio labels on the dialog background; only the
        # indicator should show the selected color.
        for control in ("TCheckbutton", "TRadiobutton"):
            style.configure(control, background=BG, foreground=FG,
                            indicatorbackground=ROW_BG)
            style.map(control,
                      background=[("selected", BG), ("active", BG),
                                  ("disabled", BG)],
                      foreground=[("disabled", MUTED), ("selected", FG),
                                  ("active", FG)],
                      indicatorbackground=[("selected", BLUE),
                                           ("disabled", ROW_BG)])
        style.configure("Treeview", background=ROW_BG, fieldbackground=ROW_BG,
                          foreground=FG, rowheight=self._px(17), borderwidth=0,
                          font="TkDefaultFont")
        # Download rows have no children: omit the otherwise empty expander
        # gutter so each file icon sits directly beside its filename.
        style.layout("Downloads.Treeview.Item", [
            ("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"sticky": "nswe"}),
            ]}),
        ])
        style.configure("Treeview.Heading", background=TOOLBAR_BG, foreground=FG,
                         relief="flat", borderwidth=0, padding=(6, 6),
                         font="MyDMBoldFont")
        style.map("Treeview.Heading", background=[("active", HOVER_BG)])
        style.map("Treeview", background=[("selected", SELECTED)],
                   foreground=[("selected", "#ffffff")])
        style.configure("Sidebar.Treeview", background=ROW_BG,
                         fieldbackground=ROW_BG, foreground=FG,
                         rowheight=self._px(17), borderwidth=0, font="TkDefaultFont")
        style.map("Sidebar.Treeview", background=[("selected", SELECTED)],
                  foreground=[("selected", "#ffffff")])
        style.configure("TScrollbar", background=TOOLBAR_BG,
                        troughcolor=HEADER_BG, bordercolor=HEADER_BG,
                        borderwidth=0, relief="flat", arrowcolor=MUTED,
                        gripcount=0, darkcolor=TOOLBAR_BG, lightcolor=TOOLBAR_BG)
        style.map("TScrollbar", background=[("active", EDGE), ("pressed", HOVER_BG)],
                  arrowcolor=[("active", FG), ("disabled", DISABLED_FG)])
        style.configure("Blue.Horizontal.TProgressbar", background=BLUE,
                        lightcolor=BLUE, darkcolor=BLUE,
                        troughcolor=EDGE, bordercolor=EDGE)

    def _file_icon(self, filename: str, path: str = ""):
        ext = os.path.splitext(filename or '')[1].lower()
        if sys.platform == "win32":
            # Executables/icons may contain their own artwork; other formats
            # share the user's Windows file-association icon per extension.
            actual = bool(path and ext in (".exe", ".ico", ".lnk") and
                          os.path.isfile(path))
            key = os.path.normcase(path) if actual else (ext or "*")
            if key not in self._shell_icons:
                png = associated_icon_png(path if actual else filename,
                                          size=self._icon_px())
                if png:
                    try:
                        self._shell_icons[key] = tk.PhotoImage(
                            data=base64.b64encode(png), format="png"
                        )
                    except tk.TclError:
                        pass
            if key in self._shell_icons:
                return self._shell_icons[key]
        # Non-Windows (or a failed Shell query): use the bundled category art.
        groups = {
            'video': ('.mp4', '.mkv', '.webm', '.avi', '.mov', '.m4v', '.flv',
                      '.m3u8', '.mpd', '.ts', '.wmv'),
            'audio': ('.mp3', '.m4a', '.wav', '.flac', '.ogg', '.aac', '.opus'),
            'archive': ('.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.iso'),
            'programs': ('.exe', '.msi', '.apk', '.deb', '.rpm', '.dmg'),
            'documents': ('.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt',
                          '.pptx', '.txt', '.csv', '.rtf', '.epub'),
            'image': ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg'),
        }
        for name, extensions in groups.items():
            if ext in extensions:
                return self._icons.get(name)
        return self._icons.get('file')

    def _tool_button(self, parent, glyph: str, label: str, color: str, command):
        """Crisp 4x-supersampled Pillow icons with a DPI-aware caption."""
        cell = tk.Frame(parent, bg=HEADER_BG, width=self._px(70),
                        height=self._px(54))
        self._toolbar_cells.append(cell)
        cell.pack(side="left", padx=1, pady=3)
        cell.pack_propagate(False)
        has_picker = glyph in ("start_queue", "stop_queue")
        # Reserve the dropdown's strip first, then center the icon and caption
        # in the remaining space so the artwork is not overlapped or off-center.
        main = tk.Frame(cell, bg=HEADER_BG)
        main.pack(fill="both", expand=True,
                  padx=(0, self._px(16)) if has_picker else 0)
        size = self._px(30)
        canvas = tk.Canvas(main, width=size, height=size, bg=HEADER_BG,
                           highlightthickness=0)
        if render_toolbar_icon_png:
            photos = self._toolbar_icons(glyph, color, size)
            icon_item = canvas.create_image(size // 2, size // 2, image=photos[0])
        else:
            draw_toolbar_icon(canvas, glyph, color, HEADER_BG)
            artwork_scale = self._scale * 30 / 48
            if artwork_scale != 1:
                canvas.scale("all", 0, 0, artwork_scale, artwork_scale)
                for item in canvas.find_all():
                    canvas.itemconfigure(
                        item, width=float(canvas.itemcget(item, "width")) * artwork_scale)
            icon_item = None
        canvas.pack(pady=(self._px(3), 0))
        caption = tk.Label(main, text=label, bg=HEADER_BG, fg=FG,
                           font="TkDefaultFont", width=9 if has_picker else 12)
        caption.pack()
        cell.icon_canvas = canvas
        cell.icon_main = main
        cell.caption = caption
        cell.toolbar_label = label
        state = {"enabled": True}

        def refresh_icon(new_size: int):
            if render_toolbar_icon_png:
                photos = self._toolbar_icons(glyph, color, new_size)
                canvas.itemconfig(icon_item, image=photos[0] if state["enabled"] else photos[1])

        cell.refresh_icon = refresh_icon

        def invoke(_=None):
            if state["enabled"]:
                command()

        def enter(_=None):
            if state["enabled"]:
                for widget in (cell, main, canvas, caption):
                    widget.configure(bg=TOOLBAR_BG)

        def leave(event=None):
            if event is not None:
                hovered = cell.winfo_containing(event.x_root, event.y_root)
                if hovered in (cell, main, canvas, caption):
                    return
            for widget in (cell, main, canvas, caption):
                widget.configure(bg=HEADER_BG)

        def set_enabled(flag: bool):
            if state["enabled"] == flag:
                return
            state["enabled"] = flag
            if render_toolbar_icon_png:
                photos = self._toolbar_icons(glyph, color, self._px(30))
                canvas.itemconfig(icon_item, image=photos[0] if flag else photos[1])
            else:
                canvas.itemconfig("toolbar-ink", fill=color if flag else DISABLED_FG)
                canvas.itemconfig("toolbar-outline", outline=color if flag else DISABLED_FG)
                canvas.itemconfig("toolbar-solid", fill=color if flag else DISABLED_FG)
                canvas.itemconfig("toolbar-tint", fill=TOOLBAR_BG if not flag else
                                  "#" + "".join(
                                      f"{round(int(HEADER_BG[i:i + 2], 16) * .84 + int(color[i:i + 2], 16) * .16):02x}"
                                      for i in (1, 3, 5)))
            caption.config(fg=FG if flag else DISABLED_FG)
            leave()

        for widget in (cell, main, canvas, caption):
            widget.bind("<Button-1>", invoke)
            widget.bind("<Enter>", enter)
            widget.bind("<Leave>", leave)
            widget.configure(cursor="hand2")
        if has_picker:
            picker = tk.Button(
                cell, text="▾", bg=HEADER_BG, fg=FG, activebackground=HOVER_BG,
                activeforeground=FG, cursor="hand2", font="TkDefaultFont",
                borderwidth=0, highlightthickness=0, padx=0, pady=0,
                relief="flat", takefocus=True)
            picker.configure(command=lambda action=glyph, widget=picker:
                             self._queue_dropdown(widget, action))
            picker.bind("<Enter>", lambda _: picker.configure(bg=HOVER_BG))
            picker.bind("<Leave>", lambda _: picker.configure(bg=HEADER_BG))
            picker.place(relx=1, anchor="ne", width=self._px(16),
                         height=self._px(54))
            cell.queue_picker = picker
        return set_enabled

    def _queue_dropdown(self, widget, action: str):
        menu = tk.Menu(self.root, tearoff=False, bg=TOOLBAR_BG, fg=FG,
                       activebackground=HOVER_BG, activeforeground=FG)
        for name in self.engine.queues:
            info = self.engine.get_queue(name) if hasattr(self.engine, "get_queue") else None
            running = bool(info and info.get("running", False))
            available = not running if action == "start_queue" else running
            menu.add_command(
                label="Main" if name == "Default" else name,
                state="normal" if available else "disabled",
                command=lambda target=name: (
                    self._start_queue_named(target) if action == "start_queue"
                    else self._stop_queue_named(target)))
        try:
            menu.tk_popup(widget.winfo_rootx(),
                          widget.winfo_rooty() + widget.winfo_height())
        finally:
            menu.grab_release()

    def _toolbar_layout(self) -> tuple[list[str], list[str]]:
        labels = [action[0] for action in TOOLBAR_ACTIONS]
        order = [label for label in self.config.get("toolbar_order", labels)
                 if label in labels]
        order += [label for label in labels if label not in order]
        visible = [label for label in self.config.get("toolbar_buttons", order)
                   if label in order]
        if not visible:
            visible = list(order)
        return order, visible

    def _build_toolbar_buttons(self):
        for child in self.toolbar.winfo_children():
            child.destroy()
        self._toolbar_cells = []
        self._actions = {}
        self._toolbar_images.clear()
        _order, visible = self._toolbar_layout()
        definitions = {action[0]: action for action in TOOLBAR_ACTIONS}
        commands = {
            "add_url": self.add_url, "resume": self.resume, "pause": self.pause,
            "stop_all": self.stop_all, "remove": self.remove,
            "clear_completed": self.clear_completed, "settings": self.settings,
            "scheduler": self.scheduler, "start_queue": self.start_queue,
            "stop_queue": self.stop_queue, "grabber": self.grabber,
            "tell_friend": self.tell_friend,
        }
        for label in visible:
            definition = definitions[label]
            _, glyph, _color, command_name = definition
            color = THEMES[self.theme_mode]["ICON_COLORS"][glyph]
            if label in TOOLBAR_SEPARATORS:
                tk.Frame(self.toolbar, bg=EDGE, width=1).pack(
                    side="left", fill="y", padx=2, pady=12)
            self._actions[label] = self._tool_button(
                self.toolbar, glyph, label, color, commands[command_name])
        self._apply_toolbar_size()
        self._update_actions()

    # ------------------------------------------------------------------ #
    def _build_ui(self):
        menu_bar = tk.Frame(self.root, bg=HEADER_BG, height=self._px(22))
        self.menu_bar = menu_bar
        menu_bar.pack(fill="x", side="top")
        menu_bar.pack_propagate(False)
        for label in ("Tasks", "File", "Downloads", "View", "Help", "Registration"):
            trigger = tk.Label(menu_bar, text=label, bg=HEADER_BG, fg=FG,
                               font="TkMenuFont", padx=8, pady=3,
                               cursor="hand2")
            trigger.pack(side="left")
            trigger.bind("<Enter>", lambda _, w=trigger: w.configure(bg=TOOLBAR_BG))
            trigger.bind("<Leave>", lambda _, w=trigger: w.configure(bg=HEADER_BG))
            trigger.bind("<Button-1>", lambda _, l=label, w=trigger:
                         self._show_menu(self._make_menu(l), w))
        toolbar = tk.Frame(self.root, bg=HEADER_BG, height=self._px(60))
        self.toolbar = toolbar
        self._toolbar_cells = []
        toolbar.pack(fill="x", side="top")
        toolbar.pack_propagate(False)
        self._build_toolbar_buttons()
        tk.Frame(self.root, bg=EDGE, height=1).pack(fill="x")

        body = tk.Frame(self.root, bg=BG)
        self.body = body
        body.pack(fill="both", expand=True, padx=4, pady=(4, 4))

        left = tk.Frame(body, bg=ROW_BG, width=self._px(172))
        self.sidebar = left
        left.pack(side="left", fill="y", padx=(0, 4))
        left.pack_propagate(False)
        tk.Label(left, text="Categories", bg=ROW_BG, fg=MUTED,
                 font="MyDMBoldFont").pack(anchor="w", padx=8, pady=(8, 6))
        self.cat_tree = ttk.Treeview(left, show="tree", selectmode="browse",
                                     style="Sidebar.Treeview")
        self.cat_tree.tag_configure("queue_running", foreground=ACCENT)
        self.cat_tree.tag_configure("queue_stopped", foreground=MUTED)
        self.cat_tree.pack(fill="both", expand=True, padx=2, pady=(0, 4))
        self._category_icons = {
            "All Downloads": "folder", "Compressed": "archive",
            "Documents": "documents", "Music": "music",
            "Programs": "programs", "Video": "video",
            "Unfinished": "unfinished", "Finished": "finished",
            "Grabber projects": "grabber", "Queues": "queues",
        }
        for key, label in [
            ("All Downloads", "All Downloads"), ("Compressed", "Compressed"),
            ("Documents", "Documents"), ("Music", "Music"),
            ("Programs", "Programs"), ("Video", "Video"),
            ("Unfinished", "Unfinished"), ("Finished", "Finished"),
            ("Grabber projects", "Grabber projects"), ("Queues", "Queues"),
        ]:
            parent = "" if key in ("All Downloads", "Unfinished", "Finished",
                                   "Grabber projects", "Queues") else "All Downloads"
            self.cat_tree.insert(parent, "end", iid=key, text=label,
                                  image=self._icons.get(self._category_icons[key]))
        self.cat_tree.item("All Downloads", open=True)
        self.cat_tree.selection_set("All Downloads")
        self.cat_tree.bind("<<TreeviewSelect>>", self._on_category)
        self.cat_tree.bind("<Button-3>", self._queue_context_menu)
        self._rebuild_queue_nodes(select=False)

        right = tk.Frame(body, bg=BG)
        self.right_frame = right
        right.pack(side="left", fill="both", expand=True)
        columns_frame = tk.Frame(right, bg=ROW_BG)
        columns_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(columns_frame, columns=COLUMNS, show="tree headings",
                                 style="Downloads.Treeview", selectmode="extended")
        self.tree.heading("#0", text="File Name",
                          command=lambda: self._toggle_sort("name"))
        self.tree.column("#0", width=self._px(HEADINGS["name"][1]),
                         minwidth=self._px(NAME_MIN_WIDTH), stretch=False, anchor="w")
        self.tree.heading("id", text="")
        for col in COLUMNS:
            text, width = HEADINGS[col]
            self.tree.heading(col, text=text,
                              command=lambda key=col: self._toggle_sort(key))
            self.tree.column(col, width=self._px(width),
                             minwidth=self._px(35) if col != "id" else 0,
                             anchor="w", stretch=False)
        self.tree.column("id", width=0, minwidth=0, stretch=False)
        self.tree.column("name", width=0, minwidth=0, stretch=False)
        self._display_columns: tuple[str, ...] = ()
        for pane in (self.tree,):
            pane.tag_configure("odd", background=ROW_ODD)
            pane.tag_configure("even", background=ROW_BG)
            pane.bind("<<TreeviewSelect>>", self._on_tree_select)
            pane.bind("<Double-1>", self._on_double_click)
            pane.bind("<Button-3>", self._context_menu)
            pane.bind("<Control-m>", lambda _: self._move_rename())
            pane.bind("<Control-a>", lambda _: self._select_all())
            pane.bind("<Escape>", lambda _: self._clear_selection())
            pane.bind("<Delete>", lambda _: self.remove())
            pane.bind("<Return>", lambda _: self.open_file())
            self._bind_width_save(pane)
        self._list_trees = (self.tree,)
        self._register_file_drag(self.tree)
        vsb = ttk.Scrollbar(columns_frame, orient="vertical", command=self._list_yview)
        self._vscroll = vsb
        hsb = ttk.Scrollbar(columns_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=lambda first, last: (
            vsb.set(first, last), self._schedule_row_lines()))
        self.tree.configure(xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        columns_frame.rowconfigure(0, weight=1)
        columns_frame.columnconfigure(0, weight=1)
        self.tree.bind("<Configure>", self._layout_columns)
        self.tree.bind("<Configure>", self._schedule_row_lines, add="+")
        self.root.bind("<Control-f>", lambda _: self.find())
        self.root.bind("<F3>", lambda _: self.find_next())

        self.detail = ttk.LabelFrame(right, text="Details", padding=(8, 4))
        self.detail_url = ttk.Label(self.detail, text="", foreground=MUTED)
        self.detail_url.pack(fill="x", anchor="w")
        self.detail_bar = ttk.Progressbar(self.detail, mode="determinate", maximum=100,
                                          style="Blue.Horizontal.TProgressbar")
        self.detail_bar.pack(fill="x", pady=4)
        self.detail_seg = ttk.Label(self.detail, text="", foreground=MUTED)
        self.detail_seg.pack(fill="x", anchor="w")

        self.status_var = tk.StringVar(value="Ready")
        tk.Label(self.root, textvariable=self.status_var, bg=HEADER_BG, fg=MUTED,
                   font="TkDefaultFont", anchor="w", padx=12, pady=5).pack(
                       fill="x", side="bottom")

    @staticmethod
    def _show_menu(menu: tk.Menu, trigger: tk.Widget):
        try:
            menu.tk_popup(trigger.winfo_rootx(),
                          trigger.winfo_rooty() + trigger.winfo_height())
        finally:
            menu.grab_release()

    def _make_menu(self, label: str) -> tk.Menu:
        """Build a menu on demand so item states reflect the current selection."""
        menu = tk.Menu(self.root, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                       activebackground=HOVER_BG, activeforeground=FG)
        task = self._selected_task()
        status = task.status if task else None
        finished = status == "completed"
        stopped = status in ("paused", "error", "canceled")
        active = status in ("downloading", "queued")

        def item(text, command=None, enabled=True):
            menu.add_command(label=text, command=command,
                             state="normal" if enabled else "disabled")

        def sub(text):
            child = tk.Menu(menu, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                             activebackground=HOVER_BG, activeforeground=FG)
            menu.add_cascade(label=text, menu=child)
            return child

        if label == "Tasks":
            item("Add new download…", self.add_url)
            item("Add batch download…", self.batch_download)
            item("Add batch download from clipboard", self.batch_from_clipboard)
            item("Run site grabber…", self.grabber)
            item("Show drop target", self.show_drop_target)
            menu.add_separator()
            export = sub("Export")
            export.add_command(label="To text file", command=lambda: self.export_jobs("text"))
            export.add_command(label="To MyDM file", command=lambda: self.export_jobs("json"))
            import_menu = sub("Import")
            import_menu.add_command(label="From text file",
                                    command=lambda: self.import_jobs("text"))
            import_menu.add_command(label="From MyDM file",
                                    command=lambda: self.import_jobs("json"))
            menu.add_separator()
            item("Exit", self.on_close)
        elif label == "File":
            item("Download Now", self._download_now, stopped or active)
            item("Stop Download", self.pause, active or status == "queued")
            item("Pause Download", self.pause, active)
            item("Remove", self.remove, bool(task))
            item("Redownload", self._redownload, finished or stopped)
            menu.add_separator()
            item("Open file", self.open_file, finished)
            item("Open folder", self.open_folder, finished)
            item("Properties…", self._properties, bool(task))
        elif label == "Downloads":
            item("Pause All", self.stop_all, any(
                t["status"] in ("downloading", "queued") for t in self.engine.list_tasks()))
            item("Stop All", self.stop_all, any(
                t["status"] in ("downloading", "queued") for t in self.engine.list_tasks()))
            item("Delete All Completed", self.clear_completed)
            menu.add_separator()
            item("Find (Ctrl-F)", self.find)
            item("Find Next (F3)", self.find_next)
            menu.add_separator()
            item("Scheduler…", self.scheduler)
            item("Queues…", self.manage_queues)
            for caption, command in (("Start queue", self._start_queue_named),
                                     ("Stop queue", self._stop_queue_named)):
                queues = sub(caption)
                for name in self.engine.queues:
                    queues.add_command(label=name,
                                       command=lambda n=name, c=command: c(n))
            speed = sub("Speed Limiter")
            speed.add_command(label="Turn on", command=lambda: self._speed_limiter(True))
            speed.add_command(label="Turn off", command=lambda: self._speed_limiter(False))
            speed.add_separator()
            speed.add_command(label="Settings…", command=self.settings)
            menu.add_separator()
            item("Options…", self.settings)
        elif label == "View":
            self._light_mode_var = tk.BooleanVar(value=self.theme_mode == "light")
            menu.add_checkbutton(label="Light mode", variable=self._light_mode_var,
                                 command=lambda: self._set_theme(
                                     "light" if self._light_mode_var.get() else "dark"))
            menu.add_separator()
            item("Show categories" if not self.config.get("show_categories", True)
                 else "Hide categories", self.toggle_categories)
            arrange = sub("Arrange files")
            self._sort_var = tk.StringVar(
                value=self.config.get("sort_column", "added"))
            for key, text in (("added", "By Order Of Addition"), ("name", "By File Name"),
                              ("size", "By Size"), ("status", "By Status"),
                              ("eta", "By Time Left"), ("rate", "By Transfer Rate"),
                              ("date", "By Last Try Date"), ("desc", "By Description"),
                              ("queue", "By Queue"),
                              ("path", "By Save Path"), ("referer", "By Referer"),
                              ("parent", "By Parent Web Page")):
                arrange.add_radiobutton(label=text, value=key,
                                        variable=self._sort_var,
                                        command=lambda k=key: self._sort_by(k))
            self._descending_var = tk.BooleanVar(
                value=not self.config.get("sort_ascending", True))
            arrange.add_separator()
            arrange.add_checkbutton(label="Descending", variable=self._descending_var,
                                    command=self._toggle_sort_direction)
            toolbar = sub("Toolbar")
            toolbar.add_command(label="Large Buttons", command=lambda: self._toolbar_size(1.15))
            toolbar.add_command(label="Small Buttons", command=lambda: self._toolbar_size(0.85))
            toolbar.add_command(label="Default size", command=lambda: self._toolbar_size(1.0))
            toolbar.add_separator()
            toolbar.add_command(label="Show / hide buttons…",
                                command=self.customize_toolbar)
            item("Customize columns…", self.customize_columns)
            item("Categories…", self.manage_categories)
            item("Details", self.toggle_details)
            menu.add_separator()
            fonts = sub("Font")
            fonts.add_command(label="Choose Font…", command=self.choose_font)
            fonts.add_command(label="Reset to default Font", command=self.reset_font)
            item("Language: English", None, False)
        elif label == "Help":
            item("Help contents", self.show_help)
            item("Tutorials", self.show_tutorials)
            item("Scheduler and queues", self.show_scheduler_help)
            item("Grabber Help", self.show_grabber_help)
            item("Tip of the Day…", self.tip_of_day)
            menu.add_separator()
            item("MyDM Home Page", self.homepage)
            item("Contact Support", self.contact)
            item("Check for updates…", self.check_updates)
            menu.add_separator()
            item("About MyDM", self.about)
            item("Tell a Friend", self.tell_friend)
        elif label == "Registration":
            item("About this build", self.about)
            item("No registration is required for MyDM", None, False)
        return menu

    # ------------------------------------------------------------------ #
    def _on_category(self, _event=None):
        if getattr(self, "_rebuilding_queue_nodes", False):
            return
        selection = self.cat_tree.selection()
        self._filter = selection[0] if selection else "All Downloads"
        if self._filter.startswith("queue:"):
            self._active_queue = self._filter.split(":", 1)[1]
            self.config["selected_queue"] = self._active_queue
            self._save_config()
        elif self._filter not in ("Queues", "All Downloads"):
            self._active_queue = ""
        self._refresh_once()

    def _rebuild_queue_nodes(self, select: bool = True):
        if not hasattr(self, "cat_tree"):
            return
        selected = self._active_queue or self.config.get("selected_queue") or "Default"
        old_selection = self.cat_tree.selection()
        self._rebuilding_queue_nodes = True
        try:
            names = list(self.engine.queues)
            wanted = {f"queue:{name}" for name in names}
            for child in self.cat_tree.get_children("Queues"):
                if child not in wanted:
                    self.cat_tree.delete(child)
            if names and selected not in names and selected != "":
                selected = "Default" if "Default" in names else names[0]
                self._active_queue = selected
            for name in names:
                iid = f"queue:{name}"
                try:
                    count = len(self.engine.queue_tasks(name))
                except Exception:
                    count = 0
                queue = None
                if hasattr(self.engine, "get_queue"):
                    try:
                        queue = self.engine.get_queue(name)
                    except Exception:
                        queue = None
                state = "Running" if queue and queue.get("running", False) else "Stopped"
                label = f"{'Main' if name == 'Default' else name} ({count}) · {state}"
                tag = "queue_running" if state == "Running" else "queue_stopped"
                if self.cat_tree.exists(iid):
                    if self.cat_tree.item(iid, "text") != label:
                        self.cat_tree.item(iid, text=label)
                    self.cat_tree.item(iid, tags=(tag,))
                else:
                    self.cat_tree.insert("Queues", "end", iid=iid,
                                         text=label, image=self._icons.get("queues"),
                                         tags=(tag,))
            if old_selection and old_selection[0].startswith("queue:"):
                target = old_selection[0]
                if self.cat_tree.exists(target):
                    self.cat_tree.selection_set(target)
                elif select:
                    self.cat_tree.selection_set("Queues")
            elif select and selected and self.cat_tree.exists(f"queue:{selected}"):
                self.cat_tree.selection_set(f"queue:{selected}")
            self.cat_tree.item("Queues", open=bool(names))
        finally:
            self._rebuilding_queue_nodes = False

    def _rebuild_project_nodes(self):
        if not hasattr(self, "cat_tree"):
            return
        projects = self.engine.list_grabber_projects() if hasattr(
            self.engine, "list_grabber_projects") else []
        wanted = {f"project:{item['name']}" for item in projects}
        for child in self.cat_tree.get_children("Grabber projects"):
            if child not in wanted:
                self.cat_tree.delete(child)
        for item in projects:
            iid = f"project:{item['name']}"
            label = f"{item['name']} ({len(item.get('files') or [])})"
            if self.cat_tree.exists(iid):
                if self.cat_tree.item(iid, "text") != label:
                    self.cat_tree.item(iid, text=label)
            else:
                self.cat_tree.insert("Grabber projects", "end", iid=iid, text=label,
                                     image=self._icons.get("grabber"))
        self.cat_tree.item("Grabber projects", open=bool(projects))

    def _delete_grabber_project(self, name: str):
        if not messagebox.askyesno(
                "Delete project",
                f"Delete grabber project “{name}”?\n\n"
                "Files already downloaded by this project are kept.",
                parent=self.root):
            return
        self.engine.delete_grabber_project(name)
        self._rebuild_project_nodes()

    def _queue_context_menu(self, event):
        iid = self.cat_tree.identify_row(event.y)
        if iid and iid.startswith("project:"):
            self.cat_tree.selection_set(iid)
            name = iid.split(":", 1)[1]
            menu = tk.Menu(self.root, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                           activebackground=HOVER_BG, activeforeground=FG)
            menu.add_command(label="Open project…",
                             command=lambda: self.grabber(
                                 self.engine.get_grabber_project(name)))
            menu.add_command(label="Delete project…",
                             command=lambda: self._delete_grabber_project(name))
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return
        if not iid or not iid.startswith("queue:"):
            return
        self.cat_tree.selection_set(iid)
        name = iid.split(":", 1)[1]
        queue = self.engine.get_queue(name) if hasattr(self.engine, "get_queue") else None
        running = bool(queue and queue.get("running", False))
        menu = tk.Menu(self.root, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                       activebackground=HOVER_BG, activeforeground=FG)
        menu.add_command(label="Start queue", command=lambda: self._start_queue_named(name),
                         state="disabled" if running else "normal")
        menu.add_command(label="Stop queue", command=lambda: self._stop_queue_named(name),
                         state="normal" if running else "disabled")
        menu.add_separator()
        menu.add_command(label="Open Scheduler…",
                         command=lambda: self.scheduler(name))
        menu.add_command(label="Remove queue…",
                         command=lambda: self._delete_named_queue(name),
                         state="disabled" if name == "Default" else "normal")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _delete_named_queue(self, name: str):
        if name == "Default":
            messagebox.showinfo(APP_NAME, "The Main download queue cannot be removed.",
                                parent=self.root)
            return
        choice = messagebox.askyesnocancel(
            "Remove queue",
            f"Remove “{name}”?\n\n"
            "Yes: move its downloads to the Main download queue.\n"
            "No: leave them paused and unassigned.\n"
            "Cancel: keep the queue.\n\n"
            "Files already downloaded and all chunks are kept.",
            parent=self.root)
        if choice is None:
            return
        move_to = "Default" if choice else None
        if hasattr(self.engine, "delete_queue"):
            self.engine.delete_queue(name, move_to=move_to)
        self.engine.queues.pop(name, None)
        self.config.get("queues", {}).pop(name, None)
        if self._active_queue == name:
            self._active_queue = "Default"
            self.config["selected_queue"] = "Default"
            self._filter = "queue:Default"
        self._save_config()
        self._rebuild_queue_nodes(select=False)
        if self._filter == "queue:Default" and self.cat_tree.exists("queue:Default"):
            self.cat_tree.selection_set("queue:Default")
        self._refresh_once()

    def _layout_columns(self, event=None):
        """Apply saved order and visibility to the single scrollable list."""
        valid = list(COLUMNS[1:])
        saved_order = [c for c in self.config.get("column_order", valid)
                       if c in valid]
        if not saved_order:
            saved_order = list(valid)
        # Ignore obsolete columns in saved layouts without disturbing order.
        new_columns = [c for c in valid if c not in saved_order]
        order = saved_order + new_columns
        saved_visible = [c for c in self.config.get("column_visible", order)
                         if c in order]
        visible = saved_visible or list(order)
        for column in new_columns:
            if column not in visible:
                visible.append(column)
        # File Name is the Treeview's icon/text column (#0), not a second
        # heading. Description is always the final visible data column.
        display = ("name",) + tuple(c for c in order
                                    if c in visible and c not in ("name", "desc")) + ("desc",)
        self._display_columns = display
        data_columns = display[1:]
        if tuple(self.tree.cget("displaycolumns")) != data_columns:
            self.tree.configure(displaycolumns=data_columns)

    def _list_yview(self, *args):
        self.tree.yview(*args)

    def _schedule_row_lines(self, _event=None):
        if self._row_lines_after is None:
            self._row_lines_after = self.root.after_idle(self._draw_row_lines)

    def _draw_row_lines(self):
        """Keep one-pixel separators on visible rows, without scanning all jobs."""
        self._row_lines_after = None
        tree = self.tree
        height = tree.winfo_height()
        if height <= 1:
            return
        step = max(1, self._px(17))
        positions = set()
        for y in range(step, height, step):
            iid = tree.identify_row(y)
            if not iid:
                continue
            box = tree.bbox(iid)
            if box and 0 < box[1] + box[3] < height:
                positions.add(box[1] + box[3] - 1)
        for index, y in enumerate(sorted(positions)):
            if index == len(self._row_lines):
                self._row_lines.append(tk.Frame(tree, bg=EDGE, height=1))
            self._row_lines[index].place(x=0, y=y, relwidth=1, height=1)
        for line in self._row_lines[len(positions):]:
            line.place_forget()

    def _bind_width_save(self, pane):
        def pressed(event):
            region = pane.identify_region(event.x, event.y)
            if (region == "separator" and
                    pane.identify_column(event.x) ==
                    f"#{len(self._display_columns) - 1}"):
                # The right edge of Description is the end of the list.
                # Only its left boundary (the preceding separator) moves.
                self._resize_start = None
                return "break"
            self._resize_start = (pane, region, event.x)

        def released(event):
            if not self._resize_start:
                return
            old_pane, region, old_x = self._resize_start
            self._resize_start = None
            if old_pane is pane and (region == "separator" or
                                     (region == "heading" and abs(event.x - old_x) > 1)):
                self._schedule_width_save()

        pane.bind("<ButtonPress-1>", pressed, add="+")
        pane.bind("<ButtonRelease-1>", released, add="+")

    def _schedule_width_save(self):
        if self._width_after:
            try:
                self.root.after_cancel(self._width_after)
            except tk.TclError:
                pass
        self._width_after = self.root.after(500, self._save_widths)

    def _save_widths(self):
        self._width_after = None
        if not hasattr(self, "tree"):
            return
        try:
            widths = dict(self.config.get("column_widths") or {})
            for column in COLUMNS[1:]:
                widths[column] = round(
                    self.tree.column("#0" if column == "name" else column,
                                     "width") / self._scale)
            self.config["column_widths"] = widths
        except tk.TclError:
            return
        self._save_config()

    def _save_config(self):
        try:
            saved = save_config(self.config)
        except Exception as exc:  # a failed save must never stop the UI timer
            saved, detail = False, str(exc)
        else:
            detail = ""
        if saved is False and not self._save_warning_shown:
            self._save_warning_shown = True
            messagebox.showwarning(
                APP_NAME,
                "MyDM could not save its settings.\n"
                f"{detail or CONFIG_PATH}\n\n"
                "Downloads already on disk are not affected.",
                parent=self.root)
        return saved is not False

    def _on_root_configure(self, event):
        if event.widget is not self.root or self.root.state() != "normal":
            return
        if self._geometry_after:
            try:
                self.root.after_cancel(self._geometry_after)
            except tk.TclError:
                pass
        self._geometry_after = self.root.after(700, self._save_geometry)

    def _save_geometry(self):
        self._geometry_after = None
        if self.root.state() != "normal":
            return
        try:
            self.config["window_geometry"] = self.root.geometry()
        except tk.TclError:
            return
        self._save_config()

    def _sync_selection(self, selection, source=None):
        if self._syncing_selection:
            return
        self._syncing_selection = True
        try:
            wanted = tuple(selection)
            for pane in getattr(self, "_list_trees", ()):
                if pane is source:
                    continue
                if tuple(pane.selection()) != wanted:
                    if wanted:
                        pane.selection_set(wanted)
                    else:
                        pane.selection_remove(pane.selection())
        finally:
            self._syncing_selection = False

    def _on_tree_select(self, event=None):
        if self._syncing_selection:
            return
        source = event.widget if event is not None else self.tree
        selection = source.selection()
        self._sync_selection(selection, source=source)
        self._on_select(selection=selection)

    def _select_all(self):
        iids = self.tree.get_children()
        for pane in self._list_trees:
            pane.selection_set(iids)
        self._on_select(selection=iids)

    def _clear_selection(self):
        for pane in self._list_trees:
            pane.selection_remove(pane.selection())
        self._on_select(selection=())

    def _on_select(self, _event=None, selection=None):
        if selection is None:
            selection = self.tree.selection()
            if not selection:
                for pane in getattr(self, "_list_trees", ()):
                    if pane.selection():
                        selection = pane.selection()
                        break
        if not selection:
            self._selected = None
        else:
            values = self.tree.item(selection[-1], "values")
            self._selected = values[0] if values else None
        self._update_actions()

    def _update_actions(self):
        """XDM-style: disable actions that make no sense for the selected row."""
        task = self._selected_task()
        status = task.status if task else None
        active = status in ("downloading", "queued")
        finished = status == "completed"
        states = {
            "Resume": status in ("paused", "error", "queued", "canceled"),
            "Stop": active,
            "Stop All": any(t.status in ("downloading", "queued") for t in self.engine.tasks),
            "Delete": bool(task),
            "Delete C...": any(t.status == "completed" for t in self.engine.tasks),
            "Refresh link": status in ("paused", "error", "canceled"),
            "Open file": finished,
            "Open folder": finished,
        }
        for label, enabled in states.items():
            setter = self._actions.get(label)
            if setter:
                setter(enabled)

    def _context_menu(self, event):
        widget = getattr(event, "widget", self.tree)
        tree = widget if widget in getattr(self, "_list_trees", ()) else self.tree
        row = tree.identify_row(event.y)
        if not row:
            return
        if row not in tree.selection():
            for pane in self._list_trees:
                pane.selection_set(row)
        else:
            self._sync_selection(tree.selection(), source=tree)
        self._on_select(selection=tree.selection())
        task = self._selected_task()
        status = task.status if task else None
        finished = status == "completed"
        stopped = status in ("paused", "error", "canceled")
        menu = tk.Menu(self.root, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                       activebackground=HOVER_BG, activeforeground=FG)

        def item(label, command=None, enabled=True):
            menu.add_command(label=label, command=command,
                             state="normal" if enabled else "disabled")

        item("Open", self.open_file, finished)
        item("Open with...", self._open_with, finished)
        item("Open folder", self.open_folder, finished)
        menu.add_separator()
        item("Move/Rename (Ctrl-M)", self._move_rename,
             status in ("queued", "paused", "error", "canceled", "completed"))
        menu.add_separator()
        item("Redownload", self._redownload,
             status in ("completed", "paused", "error", "canceled"))
        if stopped:
            item("Resume Download", self.resume)
        elif status in ("downloading", "queued"):
            item("Stop Download", self.pause)
        item("Refresh download address", self.refresh_link, stopped)
        item("Remove", self.remove, bool(task))
        menu.add_separator()
        selected_ids = self._selected_ids()
        eligible = [task_id for task_id in selected_ids
                    if (self.engine.get_task(task_id) is not None and
                        self.engine.get_task(task_id).status != "completed")]
        queue_menu = tk.Menu(menu, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                             activebackground=HOVER_BG)
        move_menu = tk.Menu(menu, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                            activebackground=HOVER_BG)
        current_queue = getattr(task, "queue_name", "") if task else ""
        for name in self.engine.queues:
            label = f"✓ {name}" if name == current_queue else name
            queue_menu.add_command(label=label,
                                   command=lambda n=name: self._assign_selected(n))
            move_menu.add_command(label=label,
                                  command=lambda n=name: self._assign_selected(n))
        menu.add_cascade(label="Add to queue", menu=queue_menu,
                         state="normal" if eligible else "disabled")
        menu.add_cascade(label="Move to queue", menu=move_menu,
                         state="normal" if eligible else "disabled")
        item("Remove from queue", self._remove_selected_from_queue,
             bool(task and getattr(task, "queue_name", "")))
        menu.add_separator()
        double_menu = tk.Menu(menu, tearoff=0, bg=TOOLBAR_BG, fg=FG,
                              activebackground=HOVER_BG)
        for label, action in (("Properties", "properties"),
                              ("Open file", "file"),
                              ("Open folder", "folder"),
                              ("Nothing", "nothing")):
            double_menu.add_command(label=label,
                                    command=lambda value=action: self._set_double_click(value))
        menu.add_cascade(label="On Double click", menu=double_menu)
        menu.add_separator()
        item("Properties", self._properties, bool(task))
        menu.tk_popup(event.x_root, event.y_root)

    def _set_double_click(self, action: str):
        self._double_click_action = action
        self.config["double_click_action"] = action
        self._save_config()

    def _on_double_click(self, event=None):
        if event is not None:
            pane = event.widget if event.widget in self._list_trees else self.tree
            row = pane.identify_row(event.y)
            if not row:
                return
            self._sync_selection((row,), source=pane)
            pane.selection_set(row)
            self._on_select(selection=(row,))
        if self._double_click_action == "properties":
            self._properties()
        elif self._double_click_action == "file":
            self.open_file()
        elif self._double_click_action == "folder":
            self.open_folder()

    def _open_with(self):
        task = self._selected_task()
        if task:
            path = self._output_path(task)
            if os.path.isfile(path):
                if sys.platform == "win32":
                    from app.windows_icons import show_open_with
                    try:
                        show_open_with(path, self.root.winfo_id())
                    except OSError as exc:
                        messagebox.showerror(APP_NAME, f"Could not open with:\n{path}\n\n{exc}",
                                             parent=self.root)
                else:
                    self._open(path)

    def _move_rename(self, task_id: str | None = None, *, parent=None) -> bool:
        task = self.engine.get_task(task_id) if task_id else self._selected_task()
        if not task or task.status not in (
                "queued", "paused", "error", "canceled", "completed"):
            return False
        if task.status == "completed" and not os.path.isfile(task.final_path):
            # A cross-volume Explorer move can remove the source without
            # preserving its file identity. Let the user relink that entry.
            chosen = filedialog.askopenfilename(
                parent=parent or self.root, initialdir=task.dest_dir,
                title="Locate moved download")
            if not chosen:
                return False
            try:
                size = getattr(task, "total_size", 0)
                if size and os.path.getsize(chosen) != size:
                    messagebox.showerror(APP_NAME, "The selected file size does not match.",
                                         parent=parent or self.root)
                    return False
                task.adopt_moved_file(task.final_path, chosen)
                return True
            except (OSError, ValueError) as exc:
                messagebox.showerror(APP_NAME, str(exc), parent=parent or self.root)
                return False
        chosen = filedialog.asksaveasfilename(parent=parent or self.root,
                                               initialdir=task.dest_dir,
                                               initialfile=os.path.basename(task.final_path or task.filename))
        if not chosen:
            return False
        if os.path.normcase(os.path.abspath(chosen)) == os.path.normcase(
                os.path.abspath(task.final_path)):
            return False
        if os.path.exists(chosen):
            messagebox.showerror(APP_NAME, "The destination file already exists.",
                                 parent=parent or self.root)
            return False
        try:
            if hasattr(task, "move_to"):
                task.move_to(chosen)
            else:
                # Compatibility for completed entries in older clients.
                shutil.move(task.final_path, chosen)
                task.final_path = chosen
                task.filename = os.path.basename(chosen)
                task.dest_dir = os.path.dirname(chosen)
                task._persist_job()
            return True
        except (OSError, ValueError) as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=parent or self.root)
            return False

    def _register_file_drag(self, tree) -> None:
        """Offer completed files to Explorer as native CF_HDROP drag sources."""
        if sys.platform != "win32":
            return
        try:
            from tkinterdnd2 import DND_FILES, TkinterDnD
            TkinterDnD._require(self.root)
            TkinterDnD.DnDWrapper.drag_source_register(tree, 1, DND_FILES)
            TkinterDnD.DnDWrapper.dnd_bind(
                tree, "<<DragInitCmd>>", self._file_drag_init)
            TkinterDnD.DnDWrapper.dnd_bind(
                tree, "<<DragEndCmd>>", self._file_drag_end)
        except (ImportError, RuntimeError, tk.TclError):
            # An optional native bridge must not prevent the UI from starting.
            return

    def _file_drag_init(self, event):
        tree = event.widget
        row = tree.identify_row(event.y_root - tree.winfo_rooty())
        if not row:
            return ("refuse_drop", "DND_Files", "")
        if row not in tree.selection():
            tree.selection_set(row)
            self._sync_selection((row,), source=tree)
        entries = []
        for iid in tree.selection():
            values = tree.item(iid, "values")
            task = self.engine.get_task(values[0]) if values else None
            if not task or task.status != "completed":
                continue
            path = self._output_path(task)
            if not os.path.isfile(path):
                continue
            location = FileLocation(path)
            if location.handle is not None:
                entries.append((task.id, path, location))
        if not entries:
            return ("refuse_drop", "DND_Files", "")
        for _, _, location in getattr(self, "_dragged_files", ()):
            location.close()
        self._dragged_files = entries
        return (("copy", "move"), "DND_Files",
                tuple(path for _, path, _ in entries))

    def _file_drag_end(self, _event):
        entries = getattr(self, "_dragged_files", ())
        self._dragged_files = ()
        missing = 0
        try:
            for task_id, source, location in entries:
                current = location.current_path()
                destination = relocated_path(source, current)
                if destination:
                    task = self.engine.get_task(task_id)
                    if task:
                        try:
                            task.adopt_moved_file(source, destination)
                        except (OSError, ValueError):
                            missing += 1
                    else:
                        missing += 1
                elif not os.path.exists(source):
                    missing += 1
        finally:
            for _, _, location in entries:
                location.close()
        if missing:
            messagebox.showwarning(
                APP_NAME,
                f"Could not locate {missing} moved file(s). "
                "Use Move/Rename to update the saved location.",
                parent=self.root)
        if entries:
            self._refresh_once()

    def _redownload(self):
        task = self._selected_task()
        if not task or task.status == "downloading":
            return
        data = {"url": task.url, "filename": task.filename, "source_url": task.source_url,
                "headers": task.headers, "threads": task.thread_count,
                "queue_name": task.queue_name, "dest_dir": task.dest_dir,
                "category": task.category, "speed_limit": task.speed_limit,
                "checksum": task.checksum, "description": task.description}
        self.engine.control(task.id, "remove")
        new = self.engine.add(**data)
        self._selected = new.id
        self._resumed_for_error.add(new.id)
        if self.engine.request_resume(new.id):
            self.engine.start_requested(new.id)
        self.open_progress_dialog(new.id)

    def _selected_ids(self) -> list[str]:
        for pane in getattr(self, "_list_trees", (self.tree,)):
            if pane.selection():
                return [pane.item(iid, "values")[0] for iid in pane.selection()
                        if pane.item(iid, "values")]
        return [self._selected] if self._selected else []

    def _add_to_queue(self, name: str):
        self._assign_selected(name)

    def _assign_selected(self, name: str):
        ids = [task_id for task_id in self._selected_ids()
               if self.engine.get_task(task_id) is not None and
               self.engine.get_task(task_id).status != "completed"]
        if not ids:
            return
        if hasattr(self.engine, "assign_jobs"):
            self.engine.assign_jobs(ids, name)
        else:
            for task_id in ids:
                task = self.engine.get_task(task_id)
                if task:
                    task.queue_name = name
                    task._persist_job()
        self._rebuild_queue_nodes(select=False)
        self.status_var.set(f"Moved {len(ids)} download(s) to {name}")
        self._refresh_once()

    def _remove_selected_from_queue(self):
        ids = self._selected_ids()
        if not ids:
            return
        if hasattr(self.engine, "remove_jobs_from_queue"):
            self.engine.remove_jobs_from_queue(ids)
        else:
            for task_id in ids:
                task = self.engine.get_task(task_id)
                if task:
                    task.queue_name = ""
                    task._persist_job()
        self._rebuild_queue_nodes(select=False)
        self.status_var.set(f"Removed {len(ids)} download(s) from their queue")
        self._refresh_once()

    def _properties(self):
        task = self._selected_task()
        if not task:
            return
        return FilePropertiesDialog(self.root, self, task)

    def _visible(self, task: dict) -> bool:
        if self._filter.startswith("queue:"):
            return task.get("queue") == self._filter.split(":", 1)[1]
        if self._filter == "All Downloads" or self._filter == "Queues":
            return True
        if self._filter == "Unfinished":
            return task["status"] in ("queued", "downloading", "paused", "error", "canceled")
        if self._filter == "Finished":
            return task["status"] == "completed"
        if self._filter == "Grabber projects":
            return False
        return task.get("category") == self._filter

    def refresh(self):
        try:
            if self._tray_events():
                return
            self._refresh_once()
        except Exception:
            # A UI rendering error must not permanently stop the update timer.
            import traceback
            traceback.print_exc()
        finally:
            if self.root.winfo_exists():
                self._refresh_after = self.root.after(300, self.refresh)

    def _fit_cell(self, text, width: int) -> str:
        """Shorten a cell value with visible three-dot truncation."""
        text = "" if text is None else str(text)
        if not text:
            return text
        font = tkfont.nametofont("TkDefaultFont")
        if font.measure(text) <= width - 8:
            return text
        ellipsis = "..."
        available = width - 8 - font.measure(ellipsis)
        if available <= 0:
            return ellipsis
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if font.measure(text[:middle]) <= available:
                low = middle
            else:
                high = middle - 1
        return text[:low].rstrip() + ellipsis

    def _cell_widths(self) -> dict[str, int]:
        widths = {name: self.tree.column(name, "width")
                  for name in COLUMNS if name not in ("id", "name")}
        # File names live in the icon column; the data-only "name" column is
        # hidden and has no width of its own.
        widths["name"] = self.tree.column("#0", "width")
        return widths

    def _refresh_once(self):
        self._process_refresh_offers()
        # File-info requests arrive from the IPC thread; open dialogs here on
        # the Tk main thread (calling Tk from another thread is unsafe).
        while not self._file_info_queue.empty():
            try:
                self.show_file_info(self._file_info_queue.get_nowait())
            except queue.Empty:
                break
        tasks = self._sorted_tasks(self.engine.list_tasks(segments=False))
        seen = set()
        total_speed = 0.0
        active = 0
        widths = self._cell_widths()
        for index, task in enumerate(tasks):
            previous = self._last_status.get(task["id"])
            if previous != task["status"]:
                if task["status"] == "completed" and previous is not None:
                    event_sounds.play(self.config, "completed")
                elif task["status"] == "error" and previous is not None:
                    event_sounds.play(self.config, "error")
                self._last_status[task["id"]] = task["status"]
            seen.add(task["id"])
            iid = self._rows.get(task["id"])
            if iid is None:
                tag = "odd" if index % 2 else "even"
                iid = self.tree.insert("", "end", values=("",), tags=(tag,))
                self._rows[task["id"]] = iid
                self._attached.add(task["id"])
            try:
                stamp = task.get("started_at") or task.get("created_at") or time.time()
                when = time.strftime("%b %d %H:%M", time.localtime(stamp))
            except Exception:
                when = ""
            pct = f"{task['progress'] * 100:.2f}%"
            rate = format_speed(task["speed"]) if task["speed"] else ""
            size = format_size(task["size"]) if task["size"] else ""
            desc = task.get("description") or ""
            # Hold the last known speed/ETA/size while a worker is stalled.
            held = self._held.setdefault(task["id"], {"rate": "", "eta": "", "size": ""})
            if task["speed"] > 0 or task["status"] not in ("downloading", "paused"):
                held["rate"] = rate
            else:
                rate = held["rate"]
            if task["status"] == "downloading":
                candidate = format_eta(task["eta"])
                if candidate and candidate != "0 sec":
                    held["eta"] = candidate
                eta = held["eta"] or "0 sec"
            elif task["status"] == "paused":
                eta = held["eta"] or ""
            else:
                eta = ""            # completed/canceled/error: clear time left
            if size:
                held["size"] = size
            else:
                size = held["size"]
            # Status is just the percentage while active (IDM style).
            status_text = (pct if task["status"] in ("downloading", "paused")
                           else task["status"])
            cached = self._row_cache.get(task["id"])
            # Treeview's name column also contains an icon. Reserve its width
            # so the truncation marker itself is not clipped by the next cell.
            display_name = self._fit_cell(task["filename"],
                                          widths["name"] - self._px(26))
            values = (task["id"], display_name,
                      self._fit_cell(size, widths["size"]),
                      self._fit_cell(status_text, widths["status"]),
                      self._fit_cell(eta, widths["eta"]),
                      self._fit_cell(rate, widths["rate"]),
                      self._fit_cell(when, widths["date"]),
                      self._fit_cell(desc, widths["desc"]))
            if values != cached:
                self.tree.item(iid, values=values)
                self._row_cache[task["id"]] = values
            if self.tree.item(iid, "text") != display_name:
                self.tree.item(iid, text=display_name)
            icon = self._file_icon(task["filename"], task.get("path") or "")
            if self._row_icons.get(task["id"]) is not icon:
                self.tree.item(iid, image=icon)
                self._row_icons[task["id"]] = icon
            if task["status"] == "downloading":
                total_speed += task["speed"]
                active += 1
            elif task["status"] == "completed" and \
                    task["id"] not in self._completion_shown and \
                    self.config.get("show_completion_notification", True):
                self._completion_shown.add(task["id"])
                DownloadCompleteWindow(self.root, self, task)
            if not self._visible(task) and task["id"] in self._attached:
                for pane in self._list_trees:
                    pane.detach(iid)
                self._attached.discard(task["id"])
            elif self._visible(task) and task["id"] not in self._attached:
                for pane in self._list_trees:
                    pane.reattach(iid, "", "end")
                self._attached.add(task["id"])
        desired = [self._rows[t["id"]] for t in tasks
                   if t["id"] in self._attached]
        if list(self.tree.get_children()) != desired:
            for position, iid in enumerate(desired):
                for pane in self._list_trees:
                    pane.move(iid, "", position)
        for task_id, iid in list(self._rows.items()):
            if task_id not in seen:
                for pane in self._list_trees:
                    pane.delete(iid)
                del self._rows[task_id]
                self._row_cache.pop(task_id, None)
                self._held.pop(task_id, None)
                self._row_icons.pop(task_id, None)
                self._attached.discard(task_id)
                self._completion_shown.discard(task_id)
                self._last_status.pop(task_id, None)
        if self._selected and self._selected not in self._attached:
            self._clear_selection()
        self._schedule_row_lines()

        for task_id, dialog in list(self._progress_dialogs.items()):
            if not dialog.winfo_exists():
                del self._progress_dialogs[task_id]
                continue
            current = next((t for t in tasks if t["id"] == task_id), None)
            if current:
                # The list refresh deliberately omits segments for speed; the
                # progress window needs them for its slot bars, so send the
                # complete task snapshot instead.
                task = self.engine.get_task(task_id)
                if task is not None and hasattr(task, "to_dict"):
                    current = task.to_dict()
                if current["status"] == "error":
                    self._close_progress_dialog(task_id, dialog)
                    self._show_download_error(task_id, current)
                else:
                    dialog.update_from(current)
                if current["status"] in ("completed", "canceled"):
                    self._close_progress_dialog(task_id, dialog)
        for task in tasks:
            if task["status"] != "error":
                self._error_shown.discard(task["id"])

        self._queue_node_tick += 1
        if self._queue_node_tick % 7 == 0:
            self._rebuild_queue_nodes(select=False)
            self._rebuild_project_nodes()
        self._update_actions()
        if self._details_visible and self._selected:
            task = self.engine.get_task(self._selected)
            if task:
                d = task.to_dict()
                self.detail_url.config(text=task.url)
                self.detail_bar["value"] = d["progress"] * 100
                self.detail_seg.config(text=(
                    f"{d['status']} · {len(d['segments'])} segment(s) · "
                    f"{format_size(d['downloaded'])}/{format_size(d['size'])}"))
        limit = self.engine.rate_limiter.global_bucket.rate
        self.status_var.set(
            f"{len(tasks)} download(s) · {active} active · {format_speed(total_speed)}"
            + (f" of {format_speed(limit)} limit" if limit else "")
            + ("   ·   Browser capture ready" if self._ipc_ok
               else "   ·   Browser capture offline")
        )
        sync_titlebars([self.root] + [child for child in self.root.winfo_children()
                                      if isinstance(child, tk.Toplevel)])

    # ------------------------------------------------------------------ #
    def _selected_task(self):
        return self.engine.get_task(self._selected) if self._selected else None

    def _check_duplicate(self, filename: str, dest_dir: str, url: str = "") -> str | None:
        """Return the filename to use, prompting only for in-UI name clashes."""
        matches = []
        for task in self.engine.tasks:
            task_dir = task.dest_dir or self.config["download_dir"]
            if (os.path.normcase(os.path.normpath(task_dir)) ==
                    os.path.normcase(os.path.normpath(dest_dir)) and
                    task.filename.lower() == filename.lower()):
                matches.append(task)
        if matches:
            same_url = any((t.url or "").rstrip('/') == url.rstrip('/')
                           for t in matches if url)
            dialog = DuplicateDialog(self.root, filename, matches[0], same_url)
            self.root.wait_window(dialog)
            choice = dialog.result
            if not choice:
                return None
            if choice == "overwrite":
                for task in matches:
                    self.engine.control(task.id, "remove")
                target = os.path.join(dest_dir, filename)
                if os.path.exists(target):
                    try:
                        os.remove(target)
                    except OSError:
                        pass
                return filename
            known = {os.path.join(dest_dir, t.filename) for t in self.engine.tasks}
            return os.path.basename(unique_path(os.path.join(dest_dir, filename), known))

        # File exists on disk but not in the UI list -> auto-number, no prompt.
        target = os.path.join(dest_dir, filename)
        if os.path.exists(target):
            return os.path.basename(unique_path(target))
        return filename

    def show_file_info(self, data: dict):
        if not self.config.get("show_file_info", True):
            name = data.get("filename") or filename_from_url(data["url"])
            folder, category = self.engine.destination_for(
                name, data.get("category") or "General", data["url"])
            data = dict(data, action="start",
                        filename=name, category=category)
            data["dest_path"] = os.path.join(folder, name)
            result = data
        else:
            data = dict(data, queues=list(self.engine.queues))
            if data.get("category") in (None, "", "General"):
                guessed = data.get("filename") or filename_from_url(data["url"])
                _folder, inferred = self.engine.destination_for(guessed, "General",
                                                                 data["url"])
                data["category"] = (inferred if inferred != "General" else
                                    ("Video" if data.get("source_url") else "General"))
            dialog = FileInfoDialog(self.root, self.config, data)
            self.root.wait_window(dialog)
            result = dialog.result
        if not result or result["action"] == "cancel":
            return
        dest_dir = os.path.dirname(result["dest_path"]) or self.config["download_dir"]
        os.makedirs(dest_dir, exist_ok=True)
        headers = dict(result.get("headers") or {})
        if result.get("referer"):
            headers["Referer"] = result["referer"]
        if result.get("cookies"):
            headers["Cookie"] = result["cookies"]
        filename = self._check_duplicate(result["filename"], dest_dir, result["url"])
        if not filename:
            return
        task = self.engine.add(
            result["url"], filename=filename, dest_dir=dest_dir,
            headers=headers, category=result["category"],
            queue_name=result.get("queue") or "Default",
            source_url=result.get("source_url") or result.get("referer"),
            description=result.get("description") or "",
        )
        if result["action"] == "later":
            task.status = "paused"
            task._persist_job(status="paused")
        else:
            # Start this download only. Starting its queue would also release
            # every pending member and persist the queue as running.
            self.engine.request_resume(task.id)
            if self.config.get("progress_view", "normal") != "none":
                self.open_progress_dialog(task.id)
            if self.config.get("progress_view") == "minimized":
                self._minimize_progress(task.id)
        if result.get("remember"):
            self.config.setdefault("category_paths", {})[result["category"]] = dest_dir
            self._save_config()

    def _close_progress_dialog(self, task_id: str, dialog=None):
        """Close a progress window exactly once, even if called repeatedly."""
        dialog = dialog or self._progress_dialogs.get(task_id)
        if dialog is None:
            return
        self._progress_dialogs.pop(task_id, None)
        try:
            if dialog.winfo_exists():
                dialog.destroy()
        except tk.TclError:
            pass

    def _show_download_error(self, task_id: str, data: dict):
        if task_id in self._error_shown:
            return
        self._error_shown.add(task_id)
        task = self.engine.get_task(task_id)
        detail = data.get("error") or "The download could not be completed."
        if (task_id in self._resumed_for_error and task is not None and
                getattr(task, "source_url", "")):
            self._resumed_for_error.discard(task_id)
            if messagebox.askyesno(
                    "Download failed",
                    f"{data['filename']} failed to resume.\n\n{detail}\n\n"
                    "Refresh its download address from the original page?",
                    parent=self.root):
                self.refresh_link(task_id)
        else:
            self._resumed_for_error.discard(task_id)
            messagebox.showerror("Download failed",
                                 f"{data['filename']} could not be downloaded.\n\n{detail}",
                                 parent=self.root)

    def _minimize_progress(self, task_id: str):
        dialog = self._progress_dialogs.get(task_id)
        if dialog and dialog.winfo_exists():
            dialog.withdraw()

    def open_progress_dialog(self, task_id: str):
        if self.config.get("progress_view", "normal") == "none":
            return
        dialog = self._progress_dialogs.get(task_id)
        if dialog is None or not dialog.winfo_exists():
            dialog = DownloadProgressDialog(self.root, self, task_id)
            self._progress_dialogs[task_id] = dialog
        else:
            dialog.deiconify()
            dialog.lift()
        # Windows can return focus to the just-closed File Info dialog's owner
        # after a Toplevel is mapped, so activate once the new window is shown.
        dialog.after_idle(lambda: dialog.winfo_exists() and (
            dialog.deiconify(), dialog.lift(), dialog.focus_force()))
        task = self.engine.get_task(task_id)
        if task:
            dialog.update_from(task.to_dict())

    def add_url(self):
        dialog = AddUrlDialog(self.root, self.config, list(self.engine.queues.keys()),
                              refresh_capture=self._offer_refresh_capture)
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        options = dict(dialog.result)
        if options.pop("refresh_claim", False):
            return  # The refresh wait consumed this URL and resumes its own job.
        manual_agent = self.config.get("manual_user_agent", "").strip()
        if manual_agent:
            options["headers"] = {"User-Agent": manual_agent}
        name = options.get("filename") or filename_from_url(options["url"])
        dest_dir = options.get("dest_dir")
        if not dest_dir:
            dest_dir, options["category"] = self.engine.destination_for(
                name, url=options["url"])
        os.makedirs(dest_dir, exist_ok=True)
        resolved = self._check_duplicate(name, dest_dir, options["url"])
        if not resolved:
            return
        options["filename"] = (resolved if options.get("filename") or resolved != name
                               else None)
        options["dest_dir"] = dest_dir
        # Without a preview, leave the name open for DownloadTask.prepare()
        # to resolve from Content-Disposition before any file worker starts.
        task = self.engine.add(**options)
        if self.engine.request_resume(task.id):
            if hasattr(self.engine, "start_requested"):
                self.engine.start_requested(task.id)
            if self.config.get("progress_view", "normal") != "none":
                self.open_progress_dialog(task.id)
            if self.config.get("progress_view") == "minimized":
                self._minimize_progress(task.id)

    def resume(self):
        task = self._selected_task()
        if not task or task.status == "completed":
            return
        self._resumed_for_error.add(task.id)
        if hasattr(self.engine, "request_resume"):
            self.engine.request_resume(task.id)
        elif task.status in ("error", "canceled"):
            task._cancel.clear()
            task._paused.clear()
            task._done.clear()
            task._refresh_attempted = False
            task.error = ""
            task.error_code = ""
            task._controller = None
            task.status = "paused"
            task.resume()
        else:
            task.resume()
        self.open_progress_dialog(task.id)

    def pause(self):
        task = self._selected_task()
        if task:
            task.pause()

    def stop_all(self):
        for task in list(self.engine.tasks):
            if task.status == "downloading":
                task.pause()
            elif task.status == "queued":
                task.status = "paused"
                task._persist_job()

    def cancel(self):
        # Same as the popup: stop at the current offset and keep all chunks.
        task = self._selected_task()
        if task and task.status in ("queued", "downloading"):
            task.pause()

    def remove(self):
        ids = [self.tree.item(iid, "values")[0] for iid in self.tree.selection()
                if self.tree.item(iid, "values")]
        if not ids:
            return
        confirmed, recycle = self._confirm_remove(len(ids))
        if not confirmed:
            return
        for task_id in ids:
            task = self.engine.get_task(task_id)
            if not task:
                continue
            if recycle and task.status == "completed":
                path = self._output_path(task)
                try:
                    recycle_file(path)
                except OSError as exc:
                    messagebox.showerror(APP_NAME, str(exc), parent=self.root)
                    continue
            self.engine.control(task_id, "remove", keep_files=not recycle)

    def _confirm_remove(self, count: int) -> tuple[bool, bool]:
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        dialog.title("Remove downloads")
        style_dialog(dialog)
        dialog.resizable(False, False)
        dialog.transient(self.root)
        result = [False, False]
        recycle = tk.BooleanVar(master=dialog, value=False)
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=f"Remove {count} selected download(s) from the list?").pack(
            anchor="w")
        # A native checkbutton with a neutral label background: only the box
        # itself changes color, not the whole caption on hover or focus.
        tk.Checkbutton(panel, text="Completely remove downloads",
                       variable=recycle, bg=BG, fg=FG, selectcolor=TOOLBAR_BG,
                       activebackground=BG, activeforeground=FG,
                       highlightthickness=0, bd=0, padx=0).pack(
                           anchor="w", pady=(12, 0))
        ttk.Label(panel, text="Checked: send downloaded files to the Recycle Bin.",
                  foreground=MUTED).pack(anchor="w", pady=(4, 0))
        buttons = ttk.Frame(panel)
        buttons.pack(anchor="e", pady=(16, 0))

        def finish(yes: bool):
            result[:] = [yes, bool(recycle.get()) if yes else False]
            dialog.destroy()

        ttk.Button(buttons, text="No", command=lambda: finish(False)).pack(
            side="right", padx=(8, 0))
        ttk.Button(buttons, text="Yes", command=lambda: finish(True)).pack(
            side="right")
        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        center_dialog(dialog, self.root)
        dialog.grab_set()
        self.root.wait_window(dialog)
        return tuple(result)

    def clear_completed(self):
        for task in list(self.engine.tasks):
            if task.status == "completed":
                self.engine.control(task.id, "remove")

    def _offer_refresh_capture(self, capture: dict, manual: bool = False):
        """Called by IPC and Add URL; never touch Tk on the IPC thread."""
        waiting = self._refresh_wait
        if not waiting:
            return None
        page = capture.get("tabUrl") or getattr(waiting.task, "source_url", "")
        capture = dict(capture, tabUrl=page)
        return waiting.task if waiting.claim(capture, manual) else None

    def _stop_refresh_wait(self):
        waiting = self._refresh_wait
        self._refresh_wait = None
        window = self._refresh_window
        self._refresh_window = None
        if window is not None and window.winfo_exists():
            window.destroy()
        if waiting:
            for capture, manual in waiting.stop():
                self._separate_refresh_capture(capture, manual)

    def _separate_refresh_capture(self, capture: dict, manual: bool):
        """A rejected or stopped offer must not disappear into the old job."""
        data = {
            "url": capture["url"], "filename": capture.get("filename") or None,
            "source_url": capture.get("sourceUrl") or capture.get("tabUrl") or "",
            "referer": capture.get("referer") or "", "cookies": capture.get("cookies") or "",
        }
        if manual:
            self.show_file_info(data)
        else:
            headers = dict(capture.get("requestHeaders") or {})
            if data["referer"]:
                headers["Referer"] = data["referer"]
            if data["cookies"]:
                headers["Cookie"] = data["cookies"]
            self.engine.add(
                data["url"], filename=data["filename"], headers=headers,
                source_url=data["source_url"],
                capture_id=capture.get("captureId") or "")

    def _process_refresh_offers(self):
        waiting = self._refresh_wait
        if not waiting:
            return
        while waiting is self._refresh_wait:
            try:
                capture, manual = waiting.offers.get_nowait()
            except queue.Empty:
                break
            if not waiting.exact(capture):
                accepted = messagebox.askyesno(
                    "Waiting for new data",
                    "Is this the new address for your expired download?\n\n"
                    f"Expected: {waiting.task.filename}\n"
                    f"Received: {capture.get('filename') or '(unknown name)'}",
                    parent=self._refresh_window or self.root)
                if not accepted:
                    self._separate_refresh_capture(capture, manual)
                    continue
            task = waiting.task
            self._stop_refresh_wait()
            headers = dict(capture.get("requestHeaders") or {})
            if capture.get("referer"):
                headers["Referer"] = capture["referer"]
            if capture.get("cookies"):
                headers["Cookie"] = capture["cookies"]
            task.requested_filename = task.filename
            task.refresh_url(capture["url"], headers)
            task.error = ""
            task.error_code = ""
            self._error_shown.discard(task.id)
            if task.status == "paused":
                task.resume()
            elif self.engine.request_resume(task.id):
                self.engine.start_requested(task.id)
            self.open_progress_dialog(task.id)
            break

    def refresh_link(self, task_id: str | None = None):
        task = self.engine.get_task(task_id) if isinstance(task_id, str) else self._selected_task()
        if not task or task.status not in ("paused", "error", "canceled", "queued"):
            return
        if not task.source_url:
            referer = next((value for key, value in task.headers.items()
                            if key.lower() == "referer" and value.startswith(
                                ("http://", "https://"))), "")
            page = simpledialog.askstring(
                "Original download page",
                "Enter the web page where this download was captured:",
                initialvalue=referer, parent=self.root)
            if page is None:
                return
            page = page.strip()
            if not page.startswith(("http://", "https://")):
                messagebox.showerror(APP_NAME, "Enter a http:// or https:// page URL.",
                                     parent=self.root)
                return
            task.source_url = page
            task._persist_job()
        if not messagebox.askokcancel(
                task.filename,
                "MyDM will open the page where this download was captured.\n"
                "Start the download again in your browser. MyDM will wait for "
                "the extension to send a new address or session data.",
                parent=self.root):
            return
        self._stop_refresh_wait()
        if task.status == "queued":
            task.status = "paused"
            task._persist_job(status="paused")
        self._refresh_wait = RefreshWait(task)
        self._refresh_window = RefreshWaitingWindow(self.root, self, task)
        if not self._open(task.source_url):
            self._stop_refresh_wait()

    def toggle_details(self, save: bool = True):
        self._details_visible = not self._details_visible
        if self._details_visible:
            self.detail.pack(fill="x", side="bottom", padx=2, pady=2)
        else:
            self.detail.pack_forget()
        self.config["show_details"] = self._details_visible
        if save:
            self._save_config()

    def scheduler(self, queue: str | None = None):
        selected = queue or self._active_queue or "Default"
        dialog = dialogs.SchedulerDialog(self.root, self.engine, selected)
        self.root.wait_window(dialog)
        self.config["queues"] = dict(self.engine.queues)
        self._save_config()
        self._rebuild_queue_nodes(select=False)
        if self._filter.startswith("queue:") and not self.cat_tree.exists(self._filter):
            self._filter = "queue:Default"
            self._active_queue = "Default"
            self.cat_tree.selection_set("queue:Default")
        if not dialog.result:
            return
        # Compatibility with the previous per-file scheduler dialog result.
        if "id" in dialog.result:
            task = self.engine.get_task(dialog.result["id"])
            if not task:
                return
            if task.status not in ("paused", "queued"):
                messagebox.showerror(APP_NAME, "Pause the download before scheduling it.",
                                     parent=self.root)
                return
            task.scheduled_start = dialog.result["scheduled_start"]
            task.queue_name = dialog.result["queue_name"]
            task.status = "queued"
            task._persist_job()
            when = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(task.scheduled_start))
            messagebox.showinfo(APP_NAME, f"Scheduled for {when}.", parent=self.root)
        self._rebuild_queue_nodes(select=False)
        self._refresh_once()

    def _queue_target(self) -> str:
        if self._active_queue:
            return self._active_queue
        task = self._selected_task()
        if task and getattr(task, "queue_name", ""):
            return task.queue_name
        return "Default"

    def start_queue(self):
        self._start_queue_named(self._queue_target())

    def stop_queue(self):
        self._stop_queue_named(self._queue_target())

    @staticmethod
    def grabber():
        messagebox.showinfo("Grabber", "Site grabber is not implemented in this build.")

    def settings(self):
        dialog = dialogs.OptionsDialog(self.root, self.config)
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        self.config.update(dialog.result)
        self._save_config()
        engine = self.engine
        engine.dest_dir = self.config["download_dir"]
        engine.temp_dir = self.config["temp_dir"]
        engine.category_router.base_dir = self.config["download_dir"]
        if hasattr(engine, "set_threads"):
            engine.set_threads(self.config["threads"])
        else:
            engine.threads = self.config["threads"]
            for task in engine.tasks:
                task.thread_count = engine.threads
        engine.site_logins = self.config.get("site_logins", [])
        engine.host_threads = self.config.get("host_threads", {})
        engine.ignore_last_modified = self.config.get("ignore_last_modified", False)
        engine.use_server_date = self.config.get("server_file_date", False)
        for task in engine.tasks:
            task.site_logins = engine.site_logins
            task.host_threads = engine.host_threads
            task.ignore_last_modified = engine.ignore_last_modified
            task.use_server_date = engine.use_server_date
            if not task._part_path:
                task.temp_dir = engine.temp_dir
        self._apply_categories()
        configure_proxy(self.config.get("proxy_url", ""),
                        self.config.get("proxy_bypass", ""))
        engine.set_global_speed(self.config.get("global_speed", 0)
                                if self._speed_limiter_on else 0)
        self._apply_columns()
        self._apply_toolbar_size()
        os.makedirs(self.config["download_dir"], exist_ok=True)

    def _output_path(self, task, path: str | None = None) -> str:
        candidates = [path, getattr(task, "final_path", "") if task else ""]
        if task:
            candidates.append(os.path.join(getattr(task, "dest_dir", "") or
                                           self.config["download_dir"], task.filename))
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                return candidate
        return next((candidate for candidate in candidates if candidate), "")

    def open_file(self, task_id: str | None = None, *, path: str | None = None) -> bool:
        task = self.engine.get_task(task_id) if task_id else self._selected_task()
        if not path and (not task or task.status != "completed"):
            return False
        target = self._output_path(task, path)
        if not os.path.isfile(target):
            messagebox.showerror(APP_NAME, f"Downloaded file not found:\n{target or '(unknown path)'}",
                                 parent=self.root)
            return False
        return self._open(target)

    def open_folder(self, task_id: str | None = None, *, path: str | None = None) -> bool:
        task = self.engine.get_task(task_id) if task_id else self._selected_task()
        if not task and not path:
            return False
        target = self._output_path(task, path)
        folder = os.path.dirname(target) if target else ""
        if not os.path.isdir(folder) and task:
            folder = getattr(task, "dest_dir", "") or self.config["download_dir"]
        if not os.path.isdir(folder):
            messagebox.showerror(APP_NAME, f"Download folder not found:\n{folder or '(unknown path)'}",
                                 parent=self.root)
            return False
        return self._open(folder)

    def _open(self, path: str, *, verb: str | None = None) -> bool:
        try:
            if sys.platform == "win32":
                if verb:
                    os.startfile(path, verb)  # noqa: S606
                else:
                    os.startfile(path)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except (OSError, ValueError) as exc:
            messagebox.showerror(APP_NAME, f"Could not open:\n{path}\n\n{exc}",
                                 parent=self.root)
            return False
        return True

    # ------------------------------------------------------------------ #
    # IDM-style menu actions
    # ------------------------------------------------------------------ #
    def _add_batch_urls(self, result: dict):
        added = 0
        for url in result["urls"]:
            if not url.startswith(("http://", "https://")):
                continue
            name = filename_from_url(url)
            folder, category = self.engine.destination_for(name, result["category"], url)
            resolved = self._check_duplicate(name, folder, url)
            if not resolved:
                continue
            task = self.engine.add(url, filename=resolved, dest_dir=folder,
                                   category=category, queue_name=result["queue"])
            if not result["start"]:
                task.status = "paused"
                task._persist_job()
            added += 1
        self.status_var.set(f"Added {added} download(s)")
        return added

    def batch_download(self):
        dialog = dialogs.BatchDialog(self.root, self.config, list(self.engine.queues))
        self.root.wait_window(dialog)
        if dialog.result:
            self._add_batch_urls(dialog.result)

    def batch_from_clipboard(self):
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        dialog = dialogs.BatchDialog(self.root, self.config, list(self.engine.queues))
        if text:
            dialog.urls.insert("1.0", text)
        self.root.wait_window(dialog)
        if dialog.result:
            self._add_batch_urls(dialog.result)

    def export_jobs(self, fmt: str):
        suffix = ".txt" if fmt == "text" else ".json"
        chosen = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=suffix,
            filetypes=[("Text files", "*.txt"), ("MyDM files", "*.json")])
        if not chosen:
            return
        tasks = self.engine.list_tasks()
        try:
            with open(chosen, "w", encoding="utf-8") as output:
                if fmt == "text":
                    for task in tasks:
                        output.write("\t".join((task["url"], task["filename"],
                                                task["category"], task["description"])) + "\n")
                else:
                    json.dump([{key: task.get(key) for key in
                                ("url", "filename", "dest_dir", "category", "description",
                                 "source_url", "queue")} for task in tasks],
                              output, indent=2)
        except OSError as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=self.root)

    def import_jobs(self, fmt: str):
        chosen = filedialog.askopenfilename(
            parent=self.root,
            filetypes=[("Text files", "*.txt"), ("MyDM files", "*.json")])
        if not chosen:
            return
        entries = []
        try:
            with open(chosen, "r", encoding="utf-8") as source:
                if fmt == "text":
                    for line in source:
                        url = line.split("\t", 1)[0].strip()
                        if url.startswith(("http://", "https://")):
                            entries.append({"url": url})
                else:
                    data = json.load(source)
                    entries = [item for item in data
                               if str(item.get("url", "")).startswith(("http://", "https://"))]
        except (OSError, ValueError) as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=self.root)
            return
        added = 0
        for item in entries:
            url = item["url"]
            name = item.get("filename") or filename_from_url(url)
            folder = item.get("dest_dir")
            if not folder:
                folder, _ = self.engine.destination_for(name, item.get("category", "General"), url)
            resolved = self._check_duplicate(name, folder, url)
            if not resolved:
                continue
            self.engine.add(url, filename=resolved, dest_dir=folder,
                            category=item.get("category", "General"),
                            queue_name=item.get("queue") or "Default",
                            source_url=item.get("source_url"),
                            description=item.get("description") or "")
            added += 1
        self.status_var.set(f"Imported {added} download(s)")

    def grabber(self, project: dict | None = None):
        dialog = dialogs.GrabberDialog(self.root, self.config, project)
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        items = getattr(dialog, "selected_items", None) or [
            {"url": url} for url in dialog.result]
        added = 0
        for item in items:
            url = item["url"]
            name = item.get("title") or filename_from_url(url)
            suggested = item.get("category") or "General"
            folder, category = self.engine.destination_for(name, suggested, url)
            resolved = self._check_duplicate(name, folder, url)
            if resolved:
                self.engine.add(url, filename=resolved, dest_dir=folder,
                                category=category, source_url=dialog.url.get())
                added += 1
        self.status_var.set(f"Added {added} grabber file(s)")

    def show_drop_target(self):
        if self._drop_target and self._drop_target.winfo_exists():
            self._drop_target.lift()
            return
        target = dialogs.DropTarget(self.root)
        target.bind("<Destroy>", lambda _event, t=target: self._collect_drop_target(t))
        self._drop_target = target

    def _collect_drop_target(self, target):
        urls = getattr(target, "result", None)
        self._drop_target = None
        if not urls:
            return
        for url in urls:
            name = filename_from_url(url)
            folder, category = self.engine.destination_for(name, "General", url)
            resolved = self._check_duplicate(name, folder, url)
            if resolved:
                self.engine.add(url, filename=resolved, dest_dir=folder, category=category)

    def find(self):
        term = simpledialog.askstring("Find", "Find in download list:", parent=self.root)
        if term:
            self._find_term = term.strip().lower()
            self._find_index = 0
            self.find_next()

    def find_next(self):
        if not self._find_term:
            self.find()
            return
        iids = [iid for iid in self.tree.get_children() if self.tree.exists(iid)]
        if not iids:
            return
        current = self.tree.selection()
        start = iids.index(current[-1]) if current and current[-1] in iids else -1
        for offset in range(1, len(iids) + 1):
            index = (start + offset) % len(iids)
            values = self.tree.item(iids[index], "values")
            task = self.engine.get_task(values[0])
            searchable = " ".join(str(v) for v in values[1:]).lower()
            if task:
                searchable += " " + (task.filename or "").lower() + \
                    " " + (task.description or "").lower()
            if self._find_term in searchable:
                for pane in self._list_trees:
                    pane.selection_set(iids[index])
                    pane.see(iids[index])
                self._on_select(selection=(iids[index],))
                self._find_index = index
                return
        messagebox.showinfo(APP_NAME, "No further matches found.", parent=self.root)

    def toggle_categories(self):
        if self.sidebar.winfo_manager() == "pack":
            self.sidebar.pack_forget()
            self.config["show_categories"] = False
        else:
            self.sidebar.pack(side="left", fill="y", padx=(0, 4), before=self.right_frame)
            self.config["show_categories"] = True
        self._save_config()

    def _sort_by(self, key: str, ascending: bool | None = None):
        if ascending is None:
            ascending = (self.config.get("sort_ascending", True)
                         if key == self.config.get("sort_column") else True)
        self.config["sort_column"] = key
        self.config["sort_ascending"] = bool(ascending)
        if hasattr(self, "_descending_var"):
            self._descending_var.set(not ascending)
        self._save_config()
        self._refresh_once()

    def _toggle_sort(self, key: str):
        if self.config.get("sort_column", "added") == key:
            ascending = not self.config.get("sort_ascending", True)
        else:
            ascending = True
        self._sort_by(key, ascending)

    def _toggle_sort_direction(self):
        self._sort_by(self.config.get("sort_column", "added"),
                      not self._descending_var.get())

    def _sorted_tasks(self, tasks: list[dict]) -> list[dict]:
        key = self.config.get("sort_column", "added")
        fields = {"added": "created_at", "name": "filename", "status": "status",
                  "eta": "eta", "rate": "speed",
                  "date": "last_attempt_at", "desc": "description",
                  "size": "size", "queue": "queue", "path": "path",
                  "referer": "referer", "parent": "source_url"}
        field = fields.get(key, "created_at")
        text_fields = {"filename", "status", "description", "queue", "path",
                       "referer", "source_url"}

        def value(task):
            if field == "last_attempt_at":
                return task.get("last_attempt_at") or task.get("started_at") or 0
            item = task.get(field)
            return str(item or "").lower() if field in text_fields else (item or 0)

        ordered = sorted(tasks, key=value)
        if not self.config.get("sort_ascending", True):
            ordered.reverse()
        return ordered

    def _apply_columns(self):
        columns = [c for c in self.config.get("column_order", []) if c in COLUMNS[1:]]
        visible = [c for c in self.config.get("column_visible", COLUMNS[1:]) if c in COLUMNS[1:]]
        if not columns:
            columns = list(COLUMNS[1:])
        if not visible:
            visible = list(columns)
        widths = self.config.get("column_widths") or {}
        for name in COLUMNS:
            if name == "id":
                continue
            legacy = self.config.get(f"pinned_{name}_width") if name in ("name", "desc") else None
            width = widths.get(name, legacy if legacy is not None else HEADINGS[name][1])
            if name == "name":
                width = max(NAME_MIN_WIDTH, width)
            self.tree.column("#0" if name == "name" else name,
                              width=self._px(width),
                              minwidth=self._px(NAME_MIN_WIDTH if name == "name" else 35),
                              stretch=name == "desc")
        self.tree.column("name", width=0, minwidth=0, stretch=False)
        self._layout_columns()

    def customize_columns(self):
        widths = {name: self.tree.column("#0" if name == "name" else name,
                                         "width") / self._scale
                  for name in COLUMNS[1:]}
        dialog = dialogs.ColumnsDialog(
            self.root, list(COLUMNS[1:]), HEADINGS, widths,
            list(self._display_columns or COLUMNS[1:]))
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        order, sizes = dialog.result
        full_order = list(getattr(dialog, "full_order", order))
        self.config["column_order"] = full_order
        self.config["column_visible"] = list(order)
        self.config["column_widths"] = {name: round(width)
                                        for name, width in sizes.items()}
        self._save_config()
        self._apply_columns()

    def customize_toolbar(self):
        labels = [action[0] for action in TOOLBAR_ACTIONS]
        order, visible = self._toolbar_layout()
        dialog = dialogs.ToolbarDialog(self.root, order, visible)
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        shown, full_order = dialog.result
        self.config["toolbar_buttons"] = list(shown)
        self.config["toolbar_order"] = list(full_order)
        self._save_config()
        self._build_toolbar_buttons()

    def _rebuild_categories(self):
        for iid in self.cat_tree.get_children():
            self.cat_tree.delete(iid)
        special = ("Unfinished", "Finished", "Grabber projects", "Queues")
        self._category_icons = {
            "All Downloads": "folder", "Compressed": "archive",
            "Documents": "documents", "Music": "music",
            "Programs": "programs", "Video": "video",
            "Unfinished": "unfinished", "Finished": "finished",
            "Grabber projects": "grabber", "Queues": "queues",
        }
        names = ["All Downloads"] + self._category_names() + list(special)
        for name in names:
            key = name if name in self._category_icons else "file"
            self._category_icons.setdefault(name, key)
            parent = "" if name in ("All Downloads",) + special else "All Downloads"
            self.cat_tree.insert(parent, "end", iid=name, text=name,
                                 image=self._icons.get(self._category_icons[name]))
        self.cat_tree.item("All Downloads", open=True)
        self.cat_tree.selection_set("All Downloads")
        self._filter = "All Downloads"

    def manage_categories(self):
        names = self._category_names()
        pick = simpledialog.askstring(
            "Categories", "Edit which category? Current: " + ", ".join(names),
            initialvalue=names[0] if names else "Video", parent=self.root)
        if not pick:
            return
        custom = self.config.setdefault("categories", {})
        existing = custom.get(pick, {"extensions": "", "folder": pick})
        dialog = dialogs.CategoryDialog(self.root, pick,
                                        existing.get("extensions", ""),
                                        existing.get("folder", pick))
        self.root.wait_window(dialog)
        if dialog.result:
            data = dialog.result
            if not data["name"]:
                return
            custom[data["name"]] = data
            self._save_config()
            self._apply_categories()
            self._rebuild_categories()

    def _toolbar_size(self, factor: float):
        self.config["toolbar_scale"] = factor
        self._apply_toolbar_size()
        self._save_config()

    def _apply_toolbar_size(self):
        factor = self.config.get("toolbar_scale", 1.0)
        for cell in self._toolbar_cells:
            caption_width = tkfont.nametofont("TkDefaultFont").measure(
                cell.toolbar_label)
            picker_width = self._px(16) if hasattr(cell, "queue_picker") else 0
            cell.configure(width=max(self._px(round(70 * factor)),
                                     caption_width + picker_width + self._px(8)),
                             height=self._px(round(54 * factor)))
            if hasattr(cell, "queue_picker"):
                cell.queue_picker.place_configure(
                    width=self._px(16), height=self._px(round(54 * factor)))
                cell.icon_main.pack_configure(padx=(0, self._px(16)))
            canvas = cell.icon_canvas
            canvas.pack_configure(pady=(self._px(3), 0))
            size = self._px(round(30 * factor))
            canvas.configure(width=size, height=size)
            if hasattr(cell, "refresh_icon"):
                cell.refresh_icon(size)

    def choose_font(self):
        current = self.config.get("ui_font") or {}
        dialog = dialogs.FontDialog(self.root, current.get("family", "Tahoma"),
                                   current.get("size", 8))
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        self.config["ui_font"] = dialog.result
        self._save_config()
        self._style()

    def reset_font(self):
        self.config.pop("ui_font", None)
        self._save_config()
        self._style()

    def _download_now(self):
        task = self._selected_task()
        if task and task.status != "completed":
            self.resume()
        elif task:
            self.open_progress_dialog(task.id)

    def _speed_limiter(self, on: bool):
        self._speed_limiter_on = on
        self.config["speed_limiter_on"] = on
        self._save_config()
        self.engine.set_global_speed(self.config.get("global_speed", 0) if on else 0)

    def manage_queues(self):
        dialog = dialogs.QueueDialog(self.root, self.engine.queues, self.engine)
        self.root.wait_window(dialog)
        if not dialog.result:
            self.config["queues"] = dict(self.engine.queues)
            self._save_config()
            self._rebuild_queue_nodes(select=False)
            return
        result = dict(dialog.result)
        for name, limit in result.items():
            if hasattr(self.engine, "create_queue"):
                existing = (self.engine.get_queue(name)
                            if hasattr(self.engine, "get_queue") else None)
                if existing:
                    self.engine.set_queue_limit(name, limit)
                else:
                    self.engine.create_queue(name, limit)
            else:
                self.engine.queues[name] = limit
        for name in list(self.engine.queues):
            if name not in result and name != "Default":
                if hasattr(self.engine, "delete_queue"):
                    self.engine.delete_queue(name, move_to="Default")
                else:
                    self.engine.queues.pop(name, None)
        self.config["queues"] = result
        self._save_config()
        self._rebuild_queue_nodes(select=False)
        self._refresh_once()

    def _start_queue_named(self, name: str):
        if hasattr(self.engine, "start_queue"):
            self.engine.start_queue(name)
        else:
            for task in list(self.engine.tasks):
                if task.queue_name == name and task.status == "paused":
                    task.resume()
        self._rebuild_queue_nodes(select=False)
        self._refresh_once()

    def _stop_queue_named(self, name: str):
        if hasattr(self.engine, "stop_queue"):
            self.engine.stop_queue(name)
        else:
            for task in list(self.engine.tasks):
                if task.queue_name != name:
                    continue
                if task.status == "downloading":
                    task.pause()
                elif task.status == "queued":
                    task.status = "paused"
                    task._persist_job()
        self._rebuild_queue_nodes(select=False)
        self._refresh_once()

    def show_help(self):
        messagebox.showinfo("MyDM Help",
                            "Add URLs with Tasks → Add new download, or let the browser\n"
                            "extension capture links. Double-click a row for properties.\n"
                            "Full documentation: README.md in the MyDM folder.",
                            parent=self.root)

    def show_tutorials(self):
        self.show_help()

    def show_scheduler_help(self):
        messagebox.showinfo("Scheduler and queues",
                            "Scheduler sets a start time for the selected download.\n"
                            "Queues can be created and limited in Downloads → Options.",
                            parent=self.root)

    def show_grabber_help(self):
        messagebox.showinfo("Site grabber",
                            "Enter a page URL and scan for downloadable links, then\n"
                            "select the ones to add. Scans are limited to one page.",
                            parent=self.root)

    def tip_of_day(self):
        messagebox.showinfo("Tip of the Day",
                            "Right-click column headings to resize columns; the list\n"
                            "scrolls horizontally when they no longer fit.",
                            parent=self.root)

    def homepage(self):
        messagebox.showinfo("MyDM", "MyDM is a local project; see README.md for details.",
                            parent=self.root)

    def contact(self):
        self.homepage()

    def check_updates(self):
        """Check the local beta feed; updates run as a detached helper."""
        if not IS_FROZEN:
            messagebox.showinfo(
                "Check for updates",
                "This is a source checkout. Installed beta builds check for "
                "updates from %LOCALAPPDATA%\\MyDM\\releases\\latest.json.",
                parent=self.root)
            return
        threading.Thread(target=self._check_updates_worker, daemon=True).start()

    def _check_updates_worker(self):
        try:
            feed = app_updater.default_feed_path(self.config)
            manifest = app_updater.check(
                feed, self.config.get("update_channel", CHANNEL),
                APP_VERSION, self.config)
        except Exception as exc:  # noqa: BLE001 - report any feed error to the UI
            self.root.after(0, lambda: messagebox.showerror(
                APP_NAME, f"Could not check for updates:\n{exc}", parent=self.root))
            return
        if manifest is None:
            self.root.after(0, self._show_no_update)
        else:
            self.root.after(0, lambda: self._offer_update(manifest))

    def _show_no_update(self):
        messagebox.showinfo(
            "Check for updates",
            f"MyDM {APP_VERSION} ({CHANNEL}) is up to date.",
            parent=self.root)

    def _offer_update(self, manifest):
        notes = str(manifest.get("notes") or "No release notes supplied.")
        message = (
            f"MyDM {manifest['version']} is available.\n"
            f"Installed version: {APP_VERSION}\n"
            f"Package size: {manifest['size'] // 1024} KB\n\n"
            f"{notes}\n\n"
            "Active downloads will pause and resume after MyDM restarts.\n"
            "Install this update?")
        if not messagebox.askyesno("MyDM beta update", message, parent=self.root):
            self.config["skipped_version"] = manifest["version"]
            self._save_config()
            return
        threading.Thread(target=self._install_update_worker,
                         args=(manifest,), daemon=True).start()

    def _install_update_worker(self, manifest):
        manifest = dict(manifest)
        manifest["old_version"] = APP_VERSION
        try:
            feed = app_updater.default_feed_path(self.config)
            package = app_updater.stage_package(manifest, feed, self.config)
            executable = app_updater.find_updater()
            process = app_updater.launch(
                manifest, package, APP_DIR, os.getpid(), executable)
        except Exception as exc:  # noqa: BLE001 - all failures stay in the UI
            self.root.after(0, lambda: messagebox.showerror(
                APP_NAME, f"Could not stage the update:\n{exc}", parent=self.root))
            return
        self.root.after(0, lambda: self._begin_update_shutdown(process))

    def _begin_update_shutdown(self, process):
        if process.poll() is not None:
            messagebox.showerror(
                APP_NAME, "The updater could not be started.", parent=self.root)
            return
        self.stop_all()
        self._save_config()
        self.root.after(150, self.on_close)

    def tell_friend(self):
        messagebox.showinfo("Tell a Friend",
                            "MyDM — an IDM-style download manager with segmented "
                            "downloads and browser capture.", parent=self.root)

    def about(self):
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME}\n\nIDM-style segmented downloader with browser capture, "
            "streaming-video detection and automatic expired-link refresh.\n\n"
            f"Version: {APP_VERSION} ({CHANNEL})\n"
            f"IPC: {self.ipc.address if self._ipc_ok else 'offline'}\n"
            f"Downloads: {self.config['download_dir']}",
        )

    def _tray_events(self):
        while True:
            try:
                action = self._tray.events.get_nowait()
            except queue.Empty:
                return False
            if action == "restore":
                self.restore_from_tray()
            elif action == "exit":
                self.on_close()
                return True

    def minimize_to_tray(self):
        if self._tray._hwnd:
            self._tray_hidden_windows = [
                child for child in self.root.winfo_children()
                if isinstance(child, tk.Toplevel) and child.winfo_viewable()
            ]
            for window in self._tray_hidden_windows:
                window.withdraw()
            self.root.withdraw()
        else:
            # Never make the window inaccessible if Explorer/the tray failed.
            self.root.iconify()

    def restore_from_tray(self):
        self.root.deiconify()
        for window in self._tray_hidden_windows:
            if window.winfo_exists():
                window.deiconify()
        self._tray_hidden_windows.clear()
        self.root.lift()
        self.root.focus_force()

    def on_close(self):
        self._tray.stop()
        for _, _, location in getattr(self, "_dragged_files", ()):
            location.close()
        self._dragged_files = ()
        for after_id in ("_width_after", "_geometry_after", "_row_lines_after",
                         "_refresh_after"):
            pending = getattr(self, after_id, None)
            if pending:
                try:
                    self.root.after_cancel(pending)
                except tk.TclError:
                    pass
                setattr(self, after_id, None)
        try:
            if self.root.state() == "normal":
                self.config["window_geometry"] = self.root.geometry()
            if hasattr(self, "tree"):
                widths = dict(self.config.get("column_widths") or {})
                for column in COLUMNS[1:]:
                    widths[column] = round(
                        self.tree.column("#0" if column == "name" else column,
                                         "width") / self._scale)
                self.config["column_widths"] = widths
            self.config["show_details"] = self._details_visible
            self.config["queues"] = dict(self.engine.queues)
            self._save_config()
        except Exception:
            pass
        self.engine.shutdown()
        self.ipc.stop()
        self.root.destroy()


def main():
    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()
    App(root)
    dark_titlebar(root)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
