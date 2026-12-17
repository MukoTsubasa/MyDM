"""Dialogs backing MyDM's IDM-style menus and tabbed Options window."""

from __future__ import annotations

import datetime as dt
import os
import queue
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

from core.credentials import make_blob
from core.linkrefresh import discover_links, fetch_page
from core.policy import DEFAULT_EXTENSIONS
from app.theme import (BG, FG, MUTED, HEADER_BG, BLUE, ACCENT, SELECTED,
                       style_dialog)
from app.window import center_dialog, dark_titlebar, refresh_titlebar


def _format_bytes(value) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return f"{number:.1f} {unit}" if unit != "B" else f"{int(number)} B"
        number /= 1024
    return ""


def _popup(dialog: tk.Toplevel, master: tk.Misc, title: str, width: int = 460) -> None:
    dialog.title(title)
    style_dialog(dialog)
    dialog.resizable(False, False)
    dialog.transient(master)
    dialog.withdraw()
    # Most callers build their controls after _popup returns. Show only once
    # those controls have determined the final size.
    redraw_timers = []

    def cancel_redraws(event):
        if event.widget is dialog:
            for timer in redraw_timers:
                try:
                    master.after_cancel(timer)
                except tk.TclError:
                    pass
            redraw_timers.clear()

    dialog.bind("<Destroy>", cancel_redraws, add="+")

    def show():
        if dialog.winfo_exists():
            center_dialog(dialog, master)
            dialog.grab_set()
            for delay in (60, 250):
                # The dialog may close before a timer fires. Scheduling on its
                # parent and canceling on Destroy avoids orphaned Tcl callbacks.
                redraw_timers.append(master.after(
                    delay, lambda: refresh_titlebar(dialog)))
    dialog.after_idle(show)


# --------------------------------------------------------------------------- #
# Options
# --------------------------------------------------------------------------- #
class OptionsDialog(tk.Toplevel):
    """Tabbed settings window: General, File Types, Connection, Save To, etc."""

    def __init__(self, master, config: dict):
        super().__init__(master)
        self.result = None
        self.config = dict(config)
        _popup(self, master, "Options", 540)

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=10, pady=10)
        self._notebook = notebook
        self._build_general(notebook)
        self._build_file_types(notebook)
        self._build_connection(notebook)
        self._build_save_to(notebook)
        self._build_downloads(notebook)
        self._build_proxy(notebook)
        self._build_logins(notebook)
        self._build_sounds(notebook)

        buttons = ttk.Frame(self)
        buttons.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="OK",
                   command=self._ok).pack(side="right")

    def _grid_entry(self, parent, row: int, label: str, variable, width: int = 44):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4)
        widget = ttk.Entry(parent, textvariable=variable, width=width)
        widget.grid(row=row, column=1, sticky="ew", pady=4)
        return widget

    def _grid_check(self, parent, row: int, label: str, variable):
        ttk.Checkbutton(parent, text=label, variable=variable).grid(
            row=row, column=0, columnspan=2, sticky="w", pady=3)

    def _build_general(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="General")
        page.columnconfigure(1, weight=1)
        self.startup = tk.BooleanVar(value=bool(self.config.get("launch_on_startup")))
        self.clipboard = tk.BooleanVar(value=bool(self.config.get("clipboard_monitor", True)))
        self.force_key = tk.StringVar(value=self.config.get("force_key", "ctrl"))
        self.prevent_key = tk.StringVar(value=self.config.get("prevent_key", "alt"))
        self._grid_check(page, 0, "Launch MyDM on Windows startup", self.startup)
        clipboard = ttk.Checkbutton(
            page, text="Monitor clipboard for download URLs (not available)",
            variable=self.clipboard, state="disabled")
        clipboard.grid(row=1, column=0, columnspan=2, sticky="w", pady=3)
        ttk.Label(page, text="Key to force capture:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Combobox(page, textvariable=self.force_key,
                     values=("ctrl", "shift", "alt", "none"), state="disabled",
                     width=12).grid(row=2, column=1, sticky="w", pady=4)
        ttk.Label(page, text="Key to bypass capture:").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Combobox(page, textvariable=self.prevent_key,
                     values=("alt", "shift", "ctrl", "none"), state="disabled",
                     width=12).grid(row=3, column=1, sticky="w", pady=4)
        ttk.Label(page, text="Capture shortcuts and clipboard monitoring are not wired\n"
                             "to the browser extensions in this build.",
                  foreground=MUTED, justify="left").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(14, 0))

    def _build_file_types(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="File Types")
        page.columnconfigure(1, weight=1)
        self.allowed_types = tk.StringVar(
            value=self.config.get("allowed_extensions", DEFAULT_EXTENSIONS))
        self.blocked_sites = tk.StringVar(value=self.config.get("blocked_sites", ""))
        self.blocked_urls = tk.StringVar(value=self.config.get("blocked_urls", ""))
        ttk.Label(page, text="Extensions captured from browsers (space separated):").grid(
            row=0, column=0, columnspan=2, sticky="w")
        tk.Text(page, height=4, width=52).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        self._allowed_text = page.grid_slaves(row=1, column=0)[0]
        self._allowed_text.insert("1.0", self.allowed_types.get())
        self._grid_entry(page, 2, "Excluded sites (* wildcards):", self.blocked_sites)
        self._grid_entry(page, 3, "Excluded URL patterns:", self.blocked_urls)

    def _build_connection(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="Connection")
        page.columnconfigure(1, weight=1)
        self.threads = tk.StringVar(value=str(self.config.get("threads", 8)))
        self.host_threads = tk.StringVar(value="\n".join(
            f"{k}={v}" for k, v in (self.config.get("host_threads") or {}).items()))
        self.global_speed = tk.StringVar(
            value=str(round(self.config.get("global_speed", 0) / 1024)))
        self._grid_entry(page, 0, "Default connections per download:", self.threads, 8)
        self._grid_entry(page, 1, "Speed limit total (KB/s, 0 = unlimited):",
                         self.global_speed, 8)
        ttk.Label(page, text="Per-server connection limits (host=threads, one per line):").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(10, 2))
        self._host_text = tk.Text(page, height=5, width=52)
        self._host_text.grid(row=3, column=0, columnspan=2, sticky="ew")
        self._host_text.insert("1.0", self.host_threads.get())

    def _build_save_to(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="Save To")
        page.columnconfigure(1, weight=1)
        self.download_dir = tk.StringVar(value=self.config.get("download_dir", ""))
        self.temp_dir = tk.StringVar(value=self.config.get("temp_dir", ""))
        self.remember = tk.BooleanVar(value=bool(self.config.get("remember_category", True)))
        self.server_date = tk.BooleanVar(value=bool(self.config.get("server_file_date", False)))
        ttk.Label(page, text="Base download folder:").grid(row=0, column=0, sticky="w")
        ttk.Entry(page, textvariable=self.download_dir, width=44).grid(
            row=0, column=1, sticky="ew", pady=2)
        ttk.Button(page, text="Browse…", command=self._browse_downloads).grid(row=0, column=2, padx=4)
        ttk.Label(page, text="Chunk temporary folder:").grid(row=1, column=0, sticky="w")
        ttk.Entry(page, textvariable=self.temp_dir, width=44).grid(
            row=1, column=1, sticky="ew", pady=2)
        ttk.Button(page, text="Browse…", command=self._browse_temp).grid(row=1, column=2, padx=4)
        self._grid_check(page, 2, "Remember the last folder used for each category", self.remember)
        self._grid_check(page, 3, "Set file date from the server's Last-Modified", self.server_date)
        ttk.Label(page, text="Category folders live under the base folder and can be\n"
                             "edited with View → Categories → Properties.",
                  foreground=MUTED, justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(10, 0))

    def _build_downloads(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="Downloads")
        page.columnconfigure(1, weight=1)
        self.show_info = tk.BooleanVar(value=bool(self.config.get("show_file_info", True)))
        self.show_complete = tk.BooleanVar(
            value=bool(self.config.get("show_completion_notification", True)))
        self.queue_panel = tk.BooleanVar(value=bool(self.config.get("show_queue_panel", False)))
        self.ignore_modified = tk.BooleanVar(
            value=bool(self.config.get("ignore_last_modified", False)))
        self.progress_view = tk.StringVar(value=self.config.get("progress_view", "normal"))
        self.user_agent = tk.StringVar(value=self.config.get("manual_user_agent", ""))
        self._grid_check(page, 0, "Show Download File Info dialog", self.show_info)
        self._grid_check(page, 1, "Show Download Complete notification", self.show_complete)
        self._grid_check(page, 2, "Show queue selector in File Info", self.queue_panel)
        self._grid_check(page, 3, "Ignore Last-Modified changes when resuming", self.ignore_modified)
        ttk.Label(page, text="Download Progress window:").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Combobox(page, textvariable=self.progress_view, state="readonly", width=16,
                     values=("normal", "minimized", "none")).grid(
            row=4, column=1, sticky="w", pady=4)
        self._grid_entry(page, 5, "User agent for manual URLs:", self.user_agent, 40)

    def _build_proxy(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="HTTP Proxy")
        page.columnconfigure(1, weight=1)
        self.proxy_url = tk.StringVar(value=self.config.get("proxy_url", ""))
        self.proxy_bypass = tk.StringVar(value=self.config.get("proxy_bypass", "localhost;127.0.0.1"))
        self._grid_entry(page, 0, "Proxy URL (http://host:port):", self.proxy_url)
        self._grid_entry(page, 1, "Bypass patterns:", self.proxy_bypass)
        ttk.Button(page, text="Get from Windows settings",
                   command=self._get_system_proxy).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(page, text="Leave blank for a direct connection.",
                  foreground=MUTED).grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))

    def _build_logins(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="Site Logins")
        self.logins = [dict(item) for item in self.config.get("site_logins", [])]
        columns = ("url", "user")
        self.login_tree = ttk.Treeview(page, columns=columns, show="headings", height=8)
        self.login_tree.heading("url", text="Site URL")
        self.login_tree.heading("user", text="User")
        self.login_tree.column("url", width=280)
        self.login_tree.column("user", width=140)
        self.login_tree.pack(fill="both", expand=True)
        for item in self.logins:
            self.login_tree.insert("", "end", values=(item.get("url", ""), item.get("user", "")))
        buttons = ttk.Frame(page)
        buttons.pack(fill="x", pady=(6, 0))
        ttk.Button(buttons, text="Add…", command=self._add_login).pack(side="left")
        ttk.Button(buttons, text="Remove", command=self._remove_login).pack(side="left", padx=6)
        ttk.Label(page, text="Passwords are encrypted for this Windows user account.",
                  foreground=MUTED).pack(anchor="w", pady=(6, 0))

    def _build_sounds(self, nb):
        page = ttk.Frame(nb, padding=10)
        nb.add(page, text="Sounds")
        page.columnconfigure(1, weight=1)
        sounds = self.config.get("sounds") or {}
        self.sound_complete = tk.StringVar(value=sounds.get("completed", ""))
        self.sound_error = tk.StringVar(value=sounds.get("error", ""))
        ttk.Label(page, text="Download complete:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(page, textvariable=self.sound_complete, width=42).grid(row=0, column=1, sticky="ew")
        ttk.Button(page, text="Browse…",
                   command=lambda: self._browse_sound(self.sound_complete)).grid(
            row=0, column=2, padx=4)
        ttk.Label(page, text="Download error:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(page, textvariable=self.sound_error, width=42).grid(row=1, column=1, sticky="ew")
        ttk.Button(page, text="Browse…",
                   command=lambda: self._browse_sound(self.sound_error)).grid(
            row=1, column=2, padx=4)
        ttk.Label(page, text="Select short .wav files. Sounds are optional.",
                  foreground=MUTED).grid(row=2, column=0, columnspan=3, sticky="w", pady=(10, 0))

    # ------------------------------------------------------------------ #
    def _browse_downloads(self):
        chosen = filedialog.askdirectory(parent=self)
        if chosen:
            self.download_dir.set(chosen)

    def _browse_temp(self):
        chosen = filedialog.askdirectory(parent=self)
        if chosen:
            self.temp_dir.set(chosen)

    def _browse_sound(self, variable):
        chosen = filedialog.askopenfilename(parent=self, filetypes=[("WAV files", "*.wav")])
        if chosen:
            variable.set(chosen)

    def _get_system_proxy(self):
        if sys.platform != "win32":
            messagebox.showinfo("Proxy", "Windows proxy settings are only available on Windows.",
                                parent=self)
            return
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            winreg.CloseKey(key)
            if enabled:
                self.proxy_url.set(server)
        except OSError:
            pass

    def _add_login(self):
        url = simpledialog.askstring("Site login", "Site URL (https://example.com):", parent=self)
        if not url:
            return
        user = simpledialog.askstring("Site login", "User name:", parent=self)
        if user is None:
            return
        password = simpledialog.askstring("Site login", "Password:", parent=self)
        if password is None:
            return
        blob = make_blob(user, password)
        if not blob:
            messagebox.showerror("Site login", "Credentials could not be protected on this system.",
                                 parent=self)
            return
        self.logins.append({"url": url, "user": user, "blob": blob})
        self.login_tree.insert("", "end", values=(url, user))

    def _remove_login(self):
        for iid in self.login_tree.selection():
            index = self.login_tree.index(iid)
            self.login_tree.delete(iid)
            if 0 <= index < len(self.logins):
                self.logins.pop(index)

    def _set_startup(self, enabled: bool) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import winreg
            if getattr(sys, "frozen", False):
                command = f'"{sys.executable}"'
            else:
                root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                command = f'"{sys.executable}" "{os.path.join(root, "run.py")}"'
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0, winreg.KEY_SET_VALUE)
            if enabled:
                winreg.SetValueEx(key, "MyDM", 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, "MyDM")
                except OSError:
                    pass
            winreg.CloseKey(key)
            return True
        except OSError:
            return False

    def _ok(self):
        result = dict(self.config)
        try:
            threads = max(1, min(32, int(self.threads.get() or 8)))
            speed = max(0, int(self.global_speed.get() or 0)) * 1024
        except ValueError:
            messagebox.showerror("Options", "Connections and speed limit must be numbers.",
                                 parent=self)
            return
        if not self.download_dir.get().strip() or not self.temp_dir.get().strip():
            messagebox.showerror("Options", "Download and chunk folders cannot be empty.",
                                 parent=self)
            return
        result.update({
            "launch_on_startup": bool(self.startup.get()),
            "clipboard_monitor": bool(self.clipboard.get()),
            "force_key": self.force_key.get(),
            "prevent_key": self.prevent_key.get(),
            "allowed_extensions": self._allowed_text.get("1.0", "end").strip(),
            "blocked_sites": self.blocked_sites.get().strip(),
            "blocked_urls": self.blocked_urls.get().strip(),
            "threads": threads,
            "global_speed": speed,
            "host_threads": self._parse_hosts(self._host_text.get("1.0", "end")),
            "download_dir": self.download_dir.get().strip(),
            "temp_dir": self.temp_dir.get().strip(),
            "remember_category": bool(self.remember.get()),
            "server_file_date": bool(self.server_date.get()),
            "show_file_info": bool(self.show_info.get()),
            "show_completion_notification": bool(self.show_complete.get()),
            "show_queue_panel": bool(self.queue_panel.get()),
            "ignore_last_modified": bool(self.ignore_modified.get()),
            "progress_view": self.progress_view.get(),
            "manual_user_agent": self.user_agent.get().strip(),
            "proxy_url": self.proxy_url.get().strip(),
            "proxy_bypass": self.proxy_bypass.get().strip(),
            "site_logins": self.logins,
            "sounds": {"completed": self.sound_complete.get().strip(),
                       "error": self.sound_error.get().strip()},
        })
        if sys.platform == "win32":
            self._set_startup(result["launch_on_startup"])
        self.result = result
        self.destroy()

    @staticmethod
    def _parse_hosts(value: str) -> dict[str, int]:
        hosts = {}
        for line in value.splitlines():
            if "=" not in line:
                continue
            host, _, number = line.partition("=")
            try:
                hosts[host.strip()] = max(1, min(32, int(number.strip())))
            except ValueError:
                continue
        return hosts


# --------------------------------------------------------------------------- #
# Batch / queue / scheduler
# --------------------------------------------------------------------------- #
class BatchDialog(tk.Toplevel):
    """Add multiple URLs from a list or a ``#`` numbered pattern."""

    def __init__(self, master, config: dict, queues: list[str]):
        super().__init__(master)
        self.result = None
        _popup(self, master, "Add batch download", 460)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="URLs (one per line):").grid(row=0, column=0, columnspan=3, sticky="w")
        self.urls = tk.Text(frame, height=7, width=54)
        self.urls.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 8))
        ttk.Label(frame, text="or pattern (# is replaced):").grid(row=2, column=0, sticky="w")
        self.pattern = ttk.Entry(frame, width=36)
        self.pattern.grid(row=2, column=1, columnspan=2, sticky="ew")
        self.first = tk.StringVar(value="1")
        self.last = tk.StringVar(value="10")
        ttk.Label(frame, text="From:").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=self.first, width=6).grid(row=3, column=1, sticky="w")
        ttk.Label(frame, text="To:").grid(row=3, column=2, sticky="w")
        ttk.Entry(frame, textvariable=self.last, width=6).grid(row=3, column=3, sticky="w")
        self.category = tk.StringVar(value="General")
        self.queue = tk.StringVar(value=queues[0] if queues else "Default")
        ttk.Label(frame, text="Category:").grid(row=4, column=0, sticky="w")
        ttk.Combobox(frame, textvariable=self.category, width=14,
                     values=("General", "Video", "Music", "Compressed",
                             "Programs", "Documents", "Images")).grid(row=4, column=1, sticky="w")
        ttk.Label(frame, text="Queue:").grid(row=4, column=2, sticky="w")
        ttk.Combobox(frame, textvariable=self.queue, values=queues,
                     width=12).grid(row=4, column=3, sticky="w")
        self.start_now = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="Start immediately (otherwise add paused)",
                        variable=self.start_now).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(8, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=6, column=0, columnspan=4, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Add", style="Accent.TButton",
                   command=self._ok).pack(side="right")

    def _ok(self):
        pattern = self.pattern.get().strip()
        if pattern:
            try:
                first, last = int(self.first.get()), int(self.last.get())
            except ValueError:
                messagebox.showerror("Batch download", "Pattern range must be numbers.", parent=self)
                return
            if last < first or last - first > 10000:
                messagebox.showerror("Batch download", "Use a range of at most 10,000 URLs.",
                                     parent=self)
                return
            urls = [pattern.replace("{#}", str(i)).replace("#", str(i))
                    for i in range(first, last + 1)]
        else:
            urls = [line.strip() for line in self.urls.get("1.0", "end").splitlines()
                    if line.strip().startswith(("http://", "https://"))]
        if not urls:
            messagebox.showerror("Batch download", "Enter at least one HTTP(S) URL.", parent=self)
            return
        self.result = {
            "urls": urls, "category": self.category.get(),
            "queue": self.queue.get(), "start": bool(self.start_now.get()),
        }
        self.destroy()


class QueueDialog(tk.Toplevel):
    """Create, edit and remove named queues with simultaneous-file limits."""

    def __init__(self, master, queues: dict[str, int], engine=None):
        super().__init__(master)
        self.result = None
        self.engine = engine
        self.queues = dict(queues)
        _popup(self, master, "Queues", 430)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frame, columns=("queue", "files", "state", "limit"),
                                 show="headings", height=9)
        for column, text, width in (("queue", "Queue", 180), ("files", "Files", 55),
                                    ("state", "State", 75), ("limit", "At once", 65)):
            self.tree.heading(column, text=text)
            self.tree.column(column, width=width, stretch=column == "queue")
        self.tree.pack(fill="both", expand=True)
        for name, limit in self.queues.items():
            self._insert(name, limit)
        form = ttk.Frame(frame)
        form.pack(fill="x", pady=(8, 0))
        self.name = tk.StringVar()
        self.limit = tk.StringVar(value="3")
        ttk.Label(form, text="New queue:").pack(side="left")
        ttk.Entry(form, textvariable=self.name, width=16).pack(side="left", padx=4)
        ttk.Label(form, text="Files at once:").pack(side="left", padx=(6, 2))
        ttk.Spinbox(form, textvariable=self.limit, from_=1, to=16,
                    width=4).pack(side="left")
        ttk.Button(form, text="Add", command=self._add).pack(side="left", padx=4)
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="Rename…", command=self._rename).pack(side="left")
        ttk.Button(actions, text="Remove", command=self._remove).pack(side="left", padx=4)
        ttk.Label(actions, text="Completed files are never deleted with a queue.",
                  foreground=MUTED).pack(side="left", padx=(8, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Apply limits", style="Accent.TButton",
                   command=self._ok).pack(side="right")

    def _queue_info(self, name):
        if self.engine and hasattr(self.engine, "get_queue"):
            try:
                return self.engine.get_queue(name) or {}
            except Exception:
                return {}
        return {}

    def _insert(self, name, limit):
        info = self._queue_info(name)
        count = 0
        if self.engine and hasattr(self.engine, "queue_tasks"):
            try:
                count = len(self.engine.queue_tasks(name))
            except Exception:
                count = 0
        state = "running" if info.get("running", True) else "stopped"
        if info.get("schedule", {}).get("enabled"):
            state += " · scheduled"
        if self.tree.exists(name):
            self.tree.item(name, values=(name, count, state, limit))
        else:
            self.tree.insert("", "end", iid=name, values=(name, count, state, limit))

    def _selected(self):
        selection = self.tree.selection()
        return selection[0] if selection else None

    def _add(self):
        name = self.name.get().strip()
        if not name:
            return
        if name.casefold() in {item.casefold() for item in self.queues}:
            messagebox.showerror("Queues", "A queue with that name already exists.",
                                 parent=self)
            return
        try:
            limit = max(1, min(16, int(self.limit.get())))
        except ValueError:
            messagebox.showerror("Queues", "The simultaneous-file limit must be a number.",
                                 parent=self)
            return
        if self.engine and hasattr(self.engine, "create_queue"):
            try:
                self.engine.create_queue(name, limit)
            except Exception:
                pass
        self.queues[name] = limit
        self._insert(name, limit)
        self.name.set("")

    def _rename(self):
        current = self._selected()
        if not current or current == "Default":
            return
        new = simpledialog.askstring("Rename queue", "New queue name:",
                                     initialvalue=current, parent=self)
        if not new or not new.strip() or new.strip() == current:
            return
        new = new.strip()
        if new.casefold() in {item.casefold() for item in self.queues}:
            messagebox.showerror("Queues", "A queue with that name already exists.",
                                 parent=self)
            return
        if self.engine and hasattr(self.engine, "rename_queue") and \
                not self.engine.rename_queue(current, new):
            messagebox.showerror("Queues", "The queue could not be renamed.", parent=self)
            return
        limit = self.queues.pop(current)
        self.queues[new] = limit
        self.tree.delete(current)
        self._insert(new, limit)

    def _remove(self):
        for name in list(self.tree.selection()):
            if name == "Default":
                messagebox.showinfo("Queues", "The Main download queue cannot be removed.",
                                    parent=self)
                continue
            choice = messagebox.askyesnocancel(
                "Remove queue", f"Remove “{name}”?\n\n"
                "Yes: move its downloads to the Main download queue.\n"
                "No: leave them paused and unassigned.\n"
                "Cancel: keep the queue.\n\n"
                "Files and chunks are always kept.", parent=self)
            if choice is None:
                continue
            if self.engine and hasattr(self.engine, "delete_queue"):
                self.engine.delete_queue(name, move_to="Default" if choice else None)
            self.queues.pop(name, None)
            self.tree.delete(name)

    def _ok(self):
        # Save edited simultaneous-file limits for every row.
        for name in self.queues:
            if self.engine and hasattr(self.engine, "set_queue_limit"):
                try:
                    self.engine.set_queue_limit(name, self.queues[name])
                except Exception:
                    pass
        self.result = self.queues
        self.destroy()


class SchedulerWindow(tk.Toplevel):
    """IDM-style per-queue scheduler with ordered Files in the queue."""

    def __init__(self, master, engine, selected: str | None = None):
        super().__init__(master)
        self.withdraw()
        self.engine = engine
        self.result = None
        self._selected_queue = None
        self._loading = False
        self._dirty = False
        self._queue_ids: dict[str, str] = {}
        self._refresh_after = None
        self._drag = None
        self._drop_marker = None
        self.title("Scheduler")
        style_dialog(self)
        self.resizable(True, True)
        self.transient(master)
        self.minsize(760, 470)

        outer = ttk.Frame(self, padding=8)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(1, weight=1)
        outer.rowconfigure(1, weight=1)

        left = ttk.Frame(outer)
        left.grid(row=0, column=0, rowspan=2, sticky="nsw", padx=(0, 8))
        ttk.Label(left, text="Queues", foreground=MUTED).pack(anchor="w")
        self.queue_tree = ttk.Treeview(left, show="tree", selectmode="browse",
                                       height=17)
        self.queue_tree.column("#0", width=220, minwidth=150, stretch=True)
        self.queue_tree.tag_configure("running", foreground=ACCENT)
        self.queue_tree.tag_configure("stopped", foreground=MUTED)
        self.queue_tree.pack(fill="y", expand=True, pady=(3, 4))
        queue_buttons = ttk.Frame(left)
        queue_buttons.pack(fill="x")
        self.new_button = ttk.Button(queue_buttons, text="New queue…", command=self._new)
        self.new_button.pack(side="left")
        self.delete_button = ttk.Button(queue_buttons, text="Delete",
                                        command=self._delete)
        self.delete_button.pack(side="left", padx=4)

        top_actions = ttk.Frame(outer)
        top_actions.grid(row=0, column=1, sticky="ew", pady=(0, 6))
        self.start_button = ttk.Button(top_actions, text="Start now",
                                       command=self._start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(top_actions, text="Stop", command=self._stop)
        self.stop_button.pack(side="left", padx=(4, 0))
        self.queue_status = ttk.Label(top_actions, text="", foreground=MUTED)
        self.queue_status.pack(side="right")

        self.notebook = ttk.Notebook(outer)
        self.notebook.grid(row=1, column=1, sticky="nsew")
        schedule = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(schedule, text="Schedule")
        files = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(files, text="Files in the queue")
        self._build_schedule(schedule)
        self._build_files(files)

        buttons = ttk.Frame(outer)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Close", command=self._close).pack(side="right", padx=(6, 0))
        self.apply_button = ttk.Button(buttons, text="Apply",
                                       command=self._apply, state="disabled")
        self.apply_button.pack(side="right")

        self._reload_queues(selected)
        for var in (self.schedule_enabled, self.mode, self.start_time,
                    self.start_year, self.start_month, self.start_day,
                    self.stop_enabled, self.stop_time, self.stop_year,
                    self.stop_month, self.stop_day, self.start_on_startup,
                    self.sync_enabled, self.sync_interval, self.limit, self.retries):
            var.trace_add("write", self._mark_dirty)
        for name, var in self.day_vars.items():
            var.trace_add("write", self._mark_dirty)
        self._dirty = False
        self.files_tree.tag_configure("drop", background=SELECTED)
        self._bind_drag()
        self._start_refresh()
        self.protocol("WM_DELETE_WINDOW", self._close)
        center_dialog(self, master)

    # ------------------------------------------------------------------ #
    def _date_controls(self, parent, prefix):
        """Year/month/day spinners: an accessible, locale-readable date control."""
        now = dt.datetime.now()
        year = tk.StringVar(value=str(now.year))
        month = tk.StringVar(value=str(now.month))
        day = tk.StringVar(value=str(now.day))
        ttk.Spinbox(parent, textvariable=year, from_=2000, to=2100, width=8,
                    style="Scheduler.TSpinbox").pack(
            side="left")
        ttk.Spinbox(parent, textvariable=month, from_=1, to=12, width=5,
                    style="Scheduler.TSpinbox").pack(
            side="left", padx=(2, 0))
        ttk.Spinbox(parent, textvariable=day, from_=1, to=31, width=5,
                    style="Scheduler.TSpinbox").pack(
            side="left", padx=(2, 0))
        setattr(self, f"{prefix}_year", year)
        setattr(self, f"{prefix}_month", month)
        setattr(self, f"{prefix}_day", day)
        return (year, month, day)

    def _build_schedule(self, page):
        page.columnconfigure(1, weight=1)
        self.schedule_enabled = tk.BooleanVar(value=False)
        ttk.Checkbutton(page, text="Enable schedule for this queue",
                        variable=self.schedule_enabled).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.mode = tk.StringVar(value="once")
        modes = ttk.Frame(page)
        modes.grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 6))
        ttk.Radiobutton(modes, text="One-time download", value="once",
                        variable=self.mode, command=self._sync_mode).pack(side="left")
        ttk.Radiobutton(modes, text="Daily / selected days", value="daily",
                        variable=self.mode, command=self._sync_mode).pack(
            side="left", padx=(14, 0))

        self.once_frame = ttk.Frame(page)
        self.once_frame.grid(row=2, column=0, columnspan=3, sticky="w", pady=4)
        ttk.Label(self.once_frame, text="Date").pack(side="left")
        self._date_controls(self.once_frame, "start")
        ttk.Label(self.once_frame, text="Start time").pack(side="left", padx=(14, 2))
        self.start_time = tk.StringVar(value="09:00")
        self.start_time_entry = ttk.Entry(self.once_frame, textvariable=self.start_time,
                                          width=8)
        self.start_time_entry.pack(side="left")

        self.stop_frame = ttk.Frame(page)
        self.stop_frame.grid(row=3, column=0, columnspan=3, sticky="w", pady=4)
        self.stop_enabled = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.stop_frame, text="Stop at", variable=self.stop_enabled,
                        command=self._sync_mode).pack(side="left")
        ttk.Label(self.stop_frame, text="Date").pack(side="left", padx=(8, 2))
        self._date_controls(self.stop_frame, "stop")
        ttk.Label(self.stop_frame, text="Stop time").pack(side="left", padx=(14, 2))
        self.stop_time = tk.StringVar(value="")
        self.stop_time_entry = ttk.Entry(self.stop_frame, textvariable=self.stop_time,
                                         width=8)
        self.stop_time_entry.pack(side="left")
        self._stop_widgets = list(self.stop_frame.winfo_children())[1:]

        self.daily_frame = ttk.Frame(page)
        self.daily_frame.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(self.daily_frame, text="Start time").pack(side="left")
        self.daily_time_entry = ttk.Entry(self.daily_frame,
                                          textvariable=self.start_time, width=8)
        self.daily_time_entry.pack(side="left", padx=(4, 10))
        ttk.Label(self.daily_frame, text="Stop time").pack(side="left")
        ttk.Entry(self.daily_frame, textvariable=self.stop_time, width=8).pack(
            side="left", padx=(4, 0))
        self.days_frame = ttk.Frame(self.daily_frame)
        self.days_frame.pack(side="left", padx=(16, 0))
        self.day_vars = {}
        for index, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
            var = tk.BooleanVar(value=True)
            self.day_vars[index] = var
            ttk.Checkbutton(self.days_frame, text=name, variable=var).grid(
                row=index // 4, column=index % 4, sticky="w", padx=(0, 8))

        self.start_on_startup = tk.BooleanVar(value=False)
        ttk.Checkbutton(page, text="Start this queue when MyDM starts",
                        variable=self.start_on_startup).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(8, 4))
        self.sync_enabled = tk.BooleanVar(value=False)
        self.sync_interval = tk.StringVar(value="3600")
        sync_row = ttk.Frame(page)
        sync_row.grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Checkbutton(sync_row, text="Periodic synchronization (keep completed files)",
                        variable=self.sync_enabled).pack(side="left")
        ttk.Label(sync_row, text="Recheck every (seconds):").pack(side="left", padx=(10, 2))
        ttk.Spinbox(sync_row, textvariable=self.sync_interval, from_=60, to=604800,
                    width=8, style="Scheduler.TSpinbox").pack(side="left")
        ttk.Label(page, text="Scheduled starts use local time. A stop time pauses "
                             "the queue without deleting partial files.",
                  foreground=MUTED, wraplength=430, justify="left").grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self._sync_mode()

    def _build_files(self, page):
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        limit_row = ttk.Frame(page)
        limit_row.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(limit_row, text="Files at once").pack(side="left")
        self.limit = tk.StringVar(value="1")
        ttk.Spinbox(limit_row, textvariable=self.limit, from_=1, to=16,
                    width=4).pack(side="left", padx=4)
        ttk.Label(limit_row, text="(simultaneous downloads)").pack(side="left")
        ttk.Label(limit_row, text="Retries:").pack(side="left", padx=(14, 2))
        self.retries = tk.StringVar(value="0")
        ttk.Spinbox(limit_row, textvariable=self.retries, from_=0, to=20,
                    width=4).pack(side="left")
        self.files_tree = ttk.Treeview(page, columns=("order", "name", "status", "size"),
                                       show="headings", height=11, selectmode="extended")
        for column, text, width in (("order", "#", 45), ("name", "File", 330),
                                    ("status", "Status", 95), ("size", "Size", 90)):
            self.files_tree.heading(column, text=text)
            self.files_tree.column(column, width=width, stretch=column == "name")
        self.files_tree.grid(row=1, column=0, columnspan=4, sticky="nsew")
        scroll = ttk.Scrollbar(page, orient="vertical", command=self.files_tree.yview)
        scroll.grid(row=1, column=4, sticky="ns")
        self.files_tree.configure(yscrollcommand=scroll.set)
        actions = ttk.Frame(page)
        actions.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.move_up_button = ttk.Button(actions, text="↑", width=3,
                                         command=lambda: self._move(-1))
        self.move_up_button.pack(side="left")
        self.move_down_button = ttk.Button(actions, text="↓", width=3,
                                           command=lambda: self._move(1))
        self.move_down_button.pack(side="left", padx=4)
        self.remove_button = ttk.Button(actions, text="✕", width=3,
                                        command=self._remove_files)
        self.remove_button.pack(side="left")

    # ------------------------------------------------------------------ #
    def _queue_label(self, info, count):
        name = "Main" if info.get("name") == "Default" else info.get("name")
        state = "Running" if info.get("running", False) else "Stopped"
        return f"{name} ({count}) · {state}"

    def _reload_queues(self, selected=None):
        selected = selected or self._selected_queue
        infos = self.engine.list_queues() if hasattr(self.engine, "list_queues") else []
        if not infos:
            infos = [{"id": 0, "name": name, "max_active": limit, "running": True,
                      "schedule": {}} for name, limit in
                     getattr(self.engine, "queues", {}).items()]
        self.queue_tree.delete(*self.queue_tree.get_children())
        self._queue_ids = {}
        chosen = None
        for position, info in enumerate(infos):
            iid = f"q{info.get('id', position)}"
            try:
                count = len(self.engine.queue_tasks(info["name"]))
            except Exception:
                count = 0
            self.queue_tree.insert("", "end", iid=iid,
                                   text=self._queue_label(info, count),
                                   tags=("running" if info.get("running", False) else "stopped",))
            self._queue_ids[iid] = info["name"]
            if info["name"] == selected:
                chosen = iid
        if chosen:
            self.queue_tree.selection_set(chosen)
            self.queue_tree.focus(chosen)
        elif self.queue_tree.get_children():
            first = self.queue_tree.get_children()[0]
            self.queue_tree.selection_set(first)
            self.queue_tree.focus(first)
        self.queue_tree.bind("<<TreeviewSelect>>", self._queue_selected)
        self._queue_selected()

    def _queue_selected(self, _event=None):
        if self._loading:
            return
        selection = self.queue_tree.selection()
        if not selection:
            return
        name = self._queue_ids.get(selection[0])
        if not name:
            return
        if self._selected_queue and name != self._selected_queue and self._dirty:
            if not self._apply(refresh=False):
                previous = next((iid for iid, item in self._queue_ids.items()
                                 if item == self._selected_queue), None)
                if previous:
                    self._loading = True
                    try:
                        self.queue_tree.selection_set(previous)
                    finally:
                        self._loading = False
                return
        queue = self.engine.get_queue(name) if hasattr(self.engine, "get_queue") else None
        if not queue:
            return
        self._selected_queue = name
        self._loading = True
        try:
            schedule = dict(queue.get("schedule") or {})
            self.schedule_enabled.set(bool(schedule.get("enabled")))
            self.mode.set(schedule.get("mode", "once"))
            if schedule.get("mode") == "daily":
                self.start_time.set(str(schedule.get("time") or "00:00"))
                stop_time = str(schedule.get("stop_time") or "")
                self.stop_time.set(stop_time)
                self.stop_enabled.set(bool(stop_time))
            else:
                start = schedule.get("start_at")
                try:
                    stamp = float(start) if start not in (None, "") else (
                        time.time() + 600)
                except (TypeError, ValueError):
                    stamp = time.time() + 600
                self._set_date("start", stamp)
                self.start_time.set(time.strftime("%H:%M", time.localtime(stamp)))
                stop = schedule.get("stop_at")
                self.stop_enabled.set(stop not in (None, ""))
                if stop not in (None, ""):
                    try:
                        self._set_date("stop", float(stop))
                        self.stop_time.set(time.strftime(
                            "%H:%M", time.localtime(float(stop))))
                    except (TypeError, ValueError, OSError):
                        self.stop_time.set("")
            self.start_on_startup.set(bool(schedule.get("start_on_startup")))
            self.sync_enabled.set(queue.get("kind") == "sync")
            self.sync_interval.set(str(schedule.get("sync_interval", 3600)))
            self.retries.set(str(schedule.get("max_retries", 0)))
            selected_days = set(schedule.get("days") or range(7))
            for index, var in self.day_vars.items():
                var.set(index in selected_days)
            self.limit.set(str(queue.get("max_active", 1)))
            self.queue_status.config(text=(
                f"{'Running' if queue.get('running', False) else 'Stopped'}"
                f" · {queue.get('max_active', 1)} files at once"
                + (" · Scheduled" if schedule.get("enabled") else "")))
            self._update_run_buttons(bool(queue.get("running", False)))
            self._load_files()
            self._sync_mode()
        finally:
            self._loading = False
        self._dirty = False
        self._update_apply_state()

    def _set_date(self, prefix: str, timestamp: float):
        parts = time.localtime(timestamp)
        getattr(self, f"{prefix}_year").set(str(parts.tm_year))
        getattr(self, f"{prefix}_month").set(str(parts.tm_mon))
        getattr(self, f"{prefix}_day").set(str(parts.tm_mday))

    def _date_value(self, prefix: str) -> dt.date:
        try:
            return dt.date(int(getattr(self, f"{prefix}_year").get()),
                           int(getattr(self, f"{prefix}_month").get()),
                           int(getattr(self, f"{prefix}_day").get()))
        except (TypeError, ValueError) as exc:
            raise ValueError("Enter a valid year, month and day.") from exc

    @staticmethod
    def _time_value(text: str) -> dt.time:
        try:
            return dt.datetime.strptime(str(text).strip(), "%H:%M").time()
        except ValueError as exc:
            raise ValueError("Use HH:MM for the time.") from exc

    def _load_files(self):
        if not self._selected_queue:
            self.files_tree.delete(*self.files_tree.get_children())
            return
        try:
            jobs = self.engine.queue_tasks(self._selected_queue)
        except Exception:
            jobs = []
        wanted = []
        for index, task in enumerate(jobs, 1):
            data = task.to_dict() if hasattr(task, "to_dict") else dict(task)
            values = (index, data["filename"], data["status"],
                      _format_bytes(data.get("size") or 0))
            wanted.append((str(data["id"]), values))
        keep = {job_id for job_id, _ in wanted}
        for iid in list(self.files_tree.get_children()):
            if iid not in keep:
                self.files_tree.delete(iid)
        for index, (job_id, values) in enumerate(wanted):
            current = self.files_tree.item(job_id, "values") if self.files_tree.exists(
                job_id) else None
            if current is None:
                self.files_tree.insert("", index, iid=job_id, values=values)
            else:
                if tuple(str(value) for value in current) != tuple(
                        str(value) for value in values):
                    self.files_tree.item(job_id, values=values)
                self.files_tree.move(job_id, "", index)

    @staticmethod
    def _status_of(iid, tree):
        values = tree.item(iid, "values")
        return str(values[2]) if len(values) > 2 else ""

    def _sections(self):
        children = list(self.files_tree.get_children())
        active = [iid for iid in children if self._status_of(
            iid, self.files_tree) in ("downloading", "probing")]
        errors = [iid for iid in children if self._status_of(
            iid, self.files_tree) == "error"]
        pending = [iid for iid in children if iid not in active and iid not in errors]
        return active, pending, errors

    def _move(self, offset):
        selected = set(self.files_tree.selection())
        if not selected or not self._selected_queue or (self._drag and
                                                        self._drag.get("moving")):
            return
        active, pending, errors = self._sections()
        for section in (pending, errors):
            indices = range(len(section)) if offset < 0 else range(len(section) - 1, -1, -1)
            for index in indices:
                target = index + offset
                if (section[index] in selected and 0 <= target < len(section) and
                        section[target] not in selected):
                    section[index], section[target] = section[target], section[index]
        try:
            self.engine.reorder_jobs(self._selected_queue, pending + errors)
        except Exception:
            return
        self._load_files()
        self.files_tree.selection_set(tuple(iid for iid in self.files_tree.get_children()
                                            if iid in selected))

    # ---------------------------------------------------------------- drag --
    def _bind_drag(self):
        tree = self.files_tree
        tree.bind("<ButtonPress-1>", self._drag_press, add="+")
        tree.bind("<B1-Motion>", self._drag_motion, add="+")
        tree.bind("<ButtonRelease-1>", self._drag_release, add="+")
        tree.bind("<Escape>", self._drag_cancel, add="+")

    def _clear_drop_marker(self):
        target = self._drop_marker
        self._drop_marker = None
        if target and self.files_tree.exists(target):
            tags = tuple(tag for tag in self.files_tree.item(target, "tags")
                         if tag != "drop")
            self.files_tree.item(target, tags=tags)

    def _drag_press(self, event):
        row = self.files_tree.identify_row(event.y)
        if not row:
            return
        selected = self.files_tree.selection()
        self._drag = {
            "start_y": event.y,
            "source": tuple(selected) if row in selected else (row,),
            "moving": False,
            "target": None,
            "side": "before",
        }

    def _drag_motion(self, event):
        drag = self._drag
        if not drag:
            return
        if not drag["moving"] and abs(event.y - drag["start_y"]) < 6:
            return
        drag["moving"] = True
        self._clear_drop_marker()
        target = self.files_tree.identify_row(event.y)
        drag["target"] = target
        drag["side"] = "before"
        if target:
            bounds = self.files_tree.bbox(target)
            if bounds and event.y >= bounds[1] + bounds[3] / 2:
                drag["side"] = "after"
            _, pending, errors = self._sections()
            source_set = set(drag["source"])
            source_section = "error" if any(iid in errors for iid in drag["source"]) else (
                "pending" if any(iid in pending for iid in drag["source"]) else "")
            target_section = "error" if target in errors else (
                "pending" if target in pending else "")
            if source_section and source_section == target_section and target not in source_set:
                tags = self.files_tree.item(target, "tags")
                self.files_tree.item(target, tags=tuple(tags) + ("drop",))
                self._drop_marker = target

    def _drop_order(self, drag):
        active, pending, errors = self._sections()
        source_set = set(drag["source"])
        target = drag["target"]
        if not target or target in source_set:
            return None
        in_pending, in_errors = target in pending, target in errors
        moving_pending = [iid for iid in pending if iid in source_set]
        moving_errors = [iid for iid in errors if iid in source_set]
        if (in_pending and not moving_pending) or (in_errors and not moving_errors):
            return None  # cross-section move: rejected
        if in_pending:
            section = [iid for iid in pending if iid not in source_set]
            moving = moving_pending
        else:
            section = [iid for iid in errors if iid not in source_set]
            moving = moving_errors
        if target not in section:
            return None
        index = section.index(target) + (0 if drag["side"] == "before" else 1)
        section[index:index] = moving
        if in_pending:
            return active, section, errors
        return active, pending, section

    def _drag_release(self, _event=None):
        drag = self._drag
        self._drag = None
        if not drag or not drag["moving"]:
            return
        self._clear_drop_marker()
        result = self._drop_order(drag)
        if not result or not self._selected_queue:
            self._load_files()
            return
        active, pending, errors = result
        try:
            saved = self.engine.reorder_jobs(self._selected_queue, pending + errors)
        except Exception:
            saved = False
        if not saved:
            messagebox.showerror("Scheduler", "The new order could not be saved.", parent=self)
            self._load_files()
            return
        self._load_files()
        self.files_tree.selection_set(tuple(
            iid for iid in self.files_tree.get_children() if iid in set(drag["source"])))

    def _drag_cancel(self, _event=None):
        if not self._drag or not self._drag.get("moving"):
            self._drag = None
            return
        self._drag = None
        self._clear_drop_marker()
        self._load_files()

    def _remove_files(self):
        ids = list(self.files_tree.selection())
        if not ids or not self._selected_queue:
            return
        if not messagebox.askyesno(
                "Remove from queue",
                "Remove the selected download(s) from this queue?\n"
                "The downloads and any partial files are kept.", parent=self):
            return
        try:
            self.engine.remove_jobs_from_queue(ids)
        except Exception:
            return
        self._reload_queues(self._selected_queue)

    def _new(self):
        name = simpledialog.askstring("New queue", "Enter queue name:", parent=self)
        if not name or not name.strip():
            return
        try:
            queue = self.engine.create_queue(name.strip(), 1)
        except Exception:
            queue = None
        if not queue:
            messagebox.showerror("Scheduler", "The queue could not be created.", parent=self)
            return
        self._reload_queues(queue["name"])

    def _delete(self):
        if not self._selected_queue:
            return
        if self._selected_queue == "Default":
            messagebox.showinfo("Scheduler", "The Main download queue cannot be deleted.",
                                parent=self)
            return
        choice = messagebox.askyesnocancel(
            "Delete queue", f"Delete “{self._selected_queue}”?\n\n"
            "Yes: move its downloads to the Main download queue.\n"
            "No: leave them paused and unassigned.\n"
            "Cancel: keep the queue.\n\n"
            "Files and chunks are always kept.", parent=self)
        if choice is None:
            return
        name = self._selected_queue
        self.engine.delete_queue(name, move_to="Default" if choice else None)
        self._reload_queues("Default")

    def _start(self):
        if self._selected_queue:
            self.engine.start_queue(self._selected_queue)
            self._refresh_status()

    def _stop(self):
        if self._selected_queue:
            self.engine.stop_queue(self._selected_queue)
            self._refresh_status()

    def _update_run_buttons(self, running: bool):
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")

    def _mark_dirty(self, *_args):
        if not self._loading:
            self._dirty = True
            self._update_apply_state()

    def _update_apply_state(self):
        info = self.engine.get_queue(self._selected_queue) if self._selected_queue else None
        changed = bool(info and self.limit.get().strip() != str(info["max_active"]))
        self.apply_button.configure(state="normal" if changed else "disabled")

    def _sync_mode(self):
        daily = self.mode.get() == "daily"
        if daily:
            self.once_frame.grid_remove()
            self.stop_frame.grid_remove()
            self.daily_frame.grid()
        else:
            self.once_frame.grid()
            self.stop_frame.grid()
            self.daily_frame.grid_remove()
            state = "normal" if self.stop_enabled.get() else "disabled"
            for child in self._stop_widgets:
                try:
                    child.configure(state=state)
                except tk.TclError:
                    pass

    def _schedule_values(self):
        startup = bool(self.start_on_startup.get())
        try:
            interval = max(60, int(self.sync_interval.get() or 3600))
        except ValueError:
            interval = 3600
        try:
            retries = max(0, min(20, int(self.retries.get() or 0)))
        except ValueError:
            retries = 0
        if not self.schedule_enabled.get():
            return {"enabled": False, "start_on_startup": startup,
                    "sync_interval": interval, "max_retries": retries}
        mode = self.mode.get()
        if mode == "daily":
            start_text = self.start_time.get().strip()
            self._time_value(start_text)
            stop = self.stop_time.get().strip()
            if stop:
                self._time_value(stop)
            days = [index for index, var in self.day_vars.items() if var.get()]
            if not days:
                raise ValueError("Select at least one day.")
            return {"enabled": True, "mode": "daily", "time": start_text,
                    "stop_time": stop, "days": days,
                    "start_on_startup": startup, "sync_interval": interval,
                    "max_retries": retries}
        start = dt.datetime.combine(self._date_value("start"),
                                    self._time_value(self.start_time.get()))
        stop = None
        if self.stop_enabled.get():
            stop = dt.datetime.combine(self._date_value("stop"),
                                       self._time_value(self.stop_time.get()))
            if stop <= start:
                raise ValueError("The stop time must be after the start time.")
        return {"enabled": True, "mode": "once", "start_at": start.timestamp(),
                "stop_at": stop.timestamp() if stop else None,
                "start_on_startup": startup, "sync_interval": interval,
                "max_retries": retries}

    def _apply(self, *, refresh=True):
        if not self._selected_queue:
            return False
        try:
            schedule = self._schedule_values()
            limit = max(1, min(16, int(self.limit.get())))
        except ValueError as exc:
            messagebox.showerror("Scheduler", str(exc), parent=self)
            return False
        if not self.engine.set_queue_limit(self._selected_queue, limit):
            messagebox.showerror("Scheduler", "The queue limit could not be saved.", parent=self)
            return False
        if not self.engine.set_queue_schedule(self._selected_queue, schedule):
            messagebox.showerror("Scheduler", "The schedule could not be saved.", parent=self)
            return False
        if hasattr(self.engine, "set_queue_kind") and not self.engine.set_queue_kind(
                self._selected_queue, "sync" if self.sync_enabled.get() else "download"):
            messagebox.showerror("Scheduler", "The queue type could not be saved.", parent=self)
            return False
        self.result = {"queue": self._selected_queue, "schedule": schedule,
                       "limit": limit}
        self._dirty = False
        self._update_apply_state()
        if refresh:
            self._reload_queues(self._selected_queue)
        return True

    def destroy(self):
        """Cancel only the UI refresh timer; never change queue running state."""
        self._stop_refresh()
        super().destroy()

    def _stop_refresh(self):
        if self._refresh_after:
            try:
                self.after_cancel(self._refresh_after)
            except tk.TclError:
                pass
            self._refresh_after = None

    def _start_refresh(self):
        self._stop_refresh()
        self._refresh_after = self.after(700, self._refresh_tick)

    def _refresh_tick(self):
        self._refresh_after = None
        if not self.winfo_exists():
            return
        try:
            self._refresh_status()
        finally:
            self._start_refresh()

    def _refresh_status(self):
        """Update labels and file rows in place; never touch queue running state."""
        for iid, name in list(self._queue_ids.items()):
            info = self.engine.get_queue(name) if hasattr(self.engine, "get_queue") else None
            if not info or not self.queue_tree.exists(iid):
                continue
            count = len(self.engine.queue_tasks(name)) if hasattr(
                self.engine, "queue_tasks") else 0
            label = self._queue_label(info, count)
            if self.queue_tree.item(iid, "text") != label:
                self.queue_tree.item(iid, text=label)
            self.queue_tree.item(iid, tags=(
                "running" if info.get("running", False) else "stopped",))
        if self._selected_queue:
            info = self.engine.get_queue(self._selected_queue)
            if info:
                self.queue_status.config(text=(
                    f"{'Running' if info.get('running', False) else 'Stopped'}"
                    f" · {info.get('max_active', 1)} files at once"
                    + (" · Scheduled" if info.get("schedule", {}).get("enabled") else "")))
                self._update_run_buttons(bool(info.get("running", False)))
        if self._drag and self._drag.get("moving"):
            return
        self._load_files()

    def _close(self):
        if self._dirty:
            if not self._apply(refresh=False):
                return
        self._stop_refresh()
        self.destroy()


# Backwards-compatible name used by callers from earlier builds.  The real
# scheduler now manages queues rather than a single download.
SchedulerDialog = SchedulerWindow


class ColumnsDialog(tk.Toplevel):
    """Choose visible columns, their order, and their widths."""

    def __init__(self, master, columns: list[str], headings: dict,
                 widths: dict[str, int], visible: list[str]):
        super().__init__(master)
        self.result = None
        self.entries = []
        self.headings = headings
        _popup(self, master, "Customize columns", 380)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        self.list = tk.Listbox(frame, height=10, selectmode="browse")
        self.list.pack(fill="both", expand=True)
        for name in columns:
            self.list.insert("end", self._label(name, name in visible, widths.get(name, 100)))
            self.entries.append([name, name in visible, widths.get(name, 100)])
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="Show / Hide", command=self._toggle).pack(side="left")
        ttk.Button(actions, text="Move up", command=lambda: self._move(-1)).pack(side="left", padx=4)
        ttk.Button(actions, text="Move down", command=lambda: self._move(1)).pack(side="left")
        ttk.Label(actions, text="Width:").pack(side="left", padx=(8, 2))
        self.width = tk.StringVar(value="100")
        ttk.Entry(actions, textvariable=self.width, width=6).pack(side="left")
        ttk.Button(actions, text="Set", command=self._set_width).pack(side="left", padx=4)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="OK",
                   command=self._ok).pack(side="right")

    def _label(self, name, shown, width):
        mark = "✓" if shown else " "
        return f" {mark}  {self.headings.get(name, (name,))[0]:<18} {width}px"

    def _refresh(self):
        self.list.delete(0, "end")
        for name, shown, width in self.entries:
            self.list.insert("end", self._label(name, shown, width))

    def _selected(self):
        selection = self.list.curselection()
        return selection[0] if selection else None

    def _toggle(self):
        index = self._selected()
        if index is None:
            return
        self.entries[index][1] = not self.entries[index][1]
        self._refresh()
        self.list.selection_set(index)

    def _move(self, offset):
        index = self._selected()
        if index is None:
            return
        target = index + offset
        if not 0 <= target < len(self.entries):
            return
        self.entries[index], self.entries[target] = self.entries[target], self.entries[index]
        self._refresh()
        self.list.selection_set(target)

    def _set_width(self):
        index = self._selected()
        if index is None:
            return
        try:
            self.entries[index][2] = max(35, int(self.width.get()))
        except ValueError:
            return
        self._refresh()
        self.list.selection_set(index)

    def _ok(self):
        self.full_order = tuple(name for name, _, _ in self.entries)
        self.result = (
            tuple(name for name, shown, _ in self.entries if shown),
            {name: width for name, _, width in self.entries},
        )
        self.destroy()


class ToolbarDialog(tk.Toplevel):
    """Choose which toolbar buttons appear and in which order."""

    def __init__(self, master, labels: list[str], visible: list[str] | None = None):
        super().__init__(master)
        self.result = None
        shown = set(visible or labels)
        self.entries = [[label, label in shown] for label in labels]
        _popup(self, master, "Customize toolbar", 360)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Check the buttons to show. Use Move Up / Move Down "
                              "to change their order.").pack(anchor="w", pady=(0, 6))
        self.list = tk.Listbox(frame, height=12, selectmode="browse")
        self.list.pack(fill="both", expand=True)
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="Show / Hide", command=self._toggle).pack(side="left")
        ttk.Button(actions, text="Move up", command=lambda: self._move(-1)).pack(
            side="left", padx=4)
        ttk.Button(actions, text="Move down", command=lambda: self._move(1)).pack(side="left")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="OK",
                   command=self._ok).pack(side="right")
        self._refresh()

    def _refresh(self):
        self.list.delete(0, "end")
        for label, shown in self.entries:
            self.list.insert("end", f" {'✓' if shown else ' '}  {label}")

    def _selected(self):
        selection = self.list.curselection()
        return selection[0] if selection else None

    def _toggle(self):
        index = self._selected()
        if index is None:
            return
        self.entries[index][1] = not self.entries[index][1]
        self._refresh()
        self.list.selection_set(index)

    def _move(self, offset):
        index = self._selected()
        if index is None:
            return
        target = index + offset
        if not 0 <= target < len(self.entries):
            return
        self.entries[index], self.entries[target] = self.entries[target], self.entries[index]
        self._refresh()
        self.list.selection_set(target)

    def _ok(self):
        self.result = ([label for label, shown in self.entries if shown],
                       [label for label, _ in self.entries])
        self.destroy()


class FontDialog(tk.Toplevel):
    """Select a font family and point size without relying on a platform API."""

    def __init__(self, master, family: str, size: int):
        super().__init__(master)
        self.result = None
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        self.family = tk.StringVar(value=family)
        self.size = tk.StringVar(value=str(size))
        ttk.Label(frame, text="Font family:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Combobox(frame, textvariable=self.family,
                     values=sorted(tkfont.families(self)), width=32).grid(
            row=0, column=1, sticky="ew", pady=4)
        ttk.Label(frame, text="Point size:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Spinbox(frame, textvariable=self.size, from_=6, to=32, width=6).grid(
            row=1, column=1, sticky="w", pady=4)
        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="OK", command=self._ok).pack(side="right", padx=6)
        _popup(self, master, "Choose Font")

    def _ok(self):
        try:
            size = int(self.size.get())
            if not 6 <= size <= 32:
                raise ValueError
        except ValueError:
            messagebox.showerror("Choose Font", "Enter a size between 6 and 32.",
                                 parent=self)
            return
        self.result = {"family": self.family.get(), "size": size}
        self.destroy()


class CategoryDialog(tk.Toplevel):
    """Edit one category's extensions and destination folder."""

    def __init__(self, master, name: str, extensions: str, folder: str):
        super().__init__(master)
        self.result = None
        _popup(self, master, "Category Properties", 380)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        self.name = tk.StringVar(value=name)
        self.ext = tk.StringVar(value=extensions)
        self.folder = tk.StringVar(value=folder)
        for row, (label, var) in enumerate((("Name:", self.name),
                                            ("Extensions:", self.ext),
                                            ("Folder:", self.folder))):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(frame, textvariable=var, width=36).grid(
                row=row, column=1, sticky="ew", pady=4)
        ttk.Label(frame, text="Folder is relative to the base download directory.",
                  foreground=MUTED).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=4, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="OK",
                   command=self._ok).pack(side="right")

    def _ok(self):
        self.result = {"name": self.name.get().strip(),
                       "extensions": self.ext.get().strip(),
                       "folder": self.folder.get().strip()}
        self.destroy()


class GrabberDialog(tk.Toplevel):
    """Project-based site grabber with bounded, cancellable scanning."""

    def __init__(self, master, config: dict, project: dict | None = None):
        super().__init__(master)
        self.result = None
        self.selected_items: list[dict] = []
        self.config = config
        self.found: list[dict] = []
        self.visited: list[str] = []
        self._scanner = None
        self._events: queue.Queue = queue.Queue()
        self._pump_after = None
        _popup(self, master, "Site grabber", 660)
        self.resizable(True, True)
        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(5, weight=1)

        self.project_name = tk.StringVar(
            value=(project or {}).get("name", ""))
        self.url = tk.StringVar(value=(project or {}).get("settings", {}).get("url", ""))
        settings = (project or {}).get("settings", {})
        self.limit = tk.StringVar(value=str(settings.get("max_files", 200)))
        self.depth = tk.StringVar(value=str(settings.get("depth", 0)))
        self.project_data = project

        ttk.Label(frame, text="Project:").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.project_name, width=24).grid(
            row=0, column=1, sticky="w")
        ttk.Label(frame, text="Start page:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(frame, textvariable=self.url, width=58).grid(
            row=1, column=1, columnspan=3, sticky="ew", pady=4)
        self.scan_button = ttk.Button(frame, text="Scan", command=self._scan)
        self.scan_button.grid(row=1, column=4, padx=(6, 0))
        self.stop_button = ttk.Button(frame, text="Stop", command=self._stop_scan,
                                      state="disabled")
        self.stop_button.grid(row=1, column=5, padx=(4, 0))

        ttk.Label(frame, text="Page levels:").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(frame, textvariable=self.depth, from_=0, to=2, width=5,
                    style="Scheduler.TSpinbox").grid(row=2, column=1, sticky="w")
        ttk.Label(frame, text="Max files:").grid(row=2, column=2, sticky="w", padx=(10, 2))
        ttk.Entry(frame, textvariable=self.limit, width=8).grid(row=2, column=3, sticky="w")
        ttk.Label(frame, text="0 scans only the start page; higher levels follow links on this site.",
                  foreground=MUTED).grid(row=2, column=4, columnspan=2, sticky="w", padx=(10, 0))

        self.progress = ttk.Label(frame, text="No scan yet.", foreground=MUTED)
        self.progress.grid(row=3, column=0, columnspan=6, sticky="w", pady=(8, 2))

        actions = ttk.Frame(frame)
        actions.grid(row=4, column=0, columnspan=6, sticky="ew", pady=(4, 2))
        ttk.Button(actions, text="Check all", command=lambda: self._check_all(True)).pack(side="left")
        ttk.Button(actions, text="Uncheck all", command=lambda: self._check_all(False)).pack(
            side="left", padx=4)
        ttk.Button(actions, text="Save project", command=self._save_project).pack(side="left")

        columns = ("use", "name", "type", "category", "source")
        self.results = ttk.Treeview(frame, columns=columns, show="headings", height=11,
                                    selectmode="extended")
        for column, text, width in (("use", "Use", 40), ("name", "File", 320),
                                    ("type", "Type", 60), ("category", "Category", 100),
                                    ("source", "Found on", 200)):
            self.results.heading(column, text=text)
            self.results.column(column, width=width, stretch=column == "name")
        self.results.grid(row=5, column=0, columnspan=6, sticky="nsew")
        self.results.bind("<Button-1>", self._toggle_selection)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.results.yview)
        scroll.grid(row=5, column=6, sticky="ns")
        self.results.configure(yscrollcommand=scroll.set)

        buttons = ttk.Frame(frame)
        buttons.grid(row=6, column=0, columnspan=6, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Add selected", style="Accent.TButton",
                   command=self._ok).pack(side="right")

        if project:
            self._load_project(project)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _settings(self) -> dict:
        return {
            "url": self.url.get().strip(),
            "max_files": int(self.limit.get() or 200),
            "depth": int(self.depth.get() or 0),
            "allowed_extensions": self.config.get("allowed_extensions", ""),
        }

    def _load_project(self, project: dict):
        self.found = list(project.get("files") or [])
        self.visited = list(project.get("visited") or [])
        self._refresh_results()
        self.progress.configure(
            text=f"Loaded {len(self.found)} file(s) from project “{project.get('name')}”.")

    def _refresh_results(self):
        self.results.delete(*self.results.get_children())
        for index, item in enumerate(self.found):
            self.results.insert("", "end", iid=str(index), values=(
                "✓" if item.get("selected") else "",
                item.get("title") or item["url"].rsplit("/", 1)[-1],
                (item.get("ext") or "file").upper(),
                item.get("category", "General"),
                item.get("source_page", ""),
            ))

    def _toggle_selection(self, event):
        row = self.results.identify_row(event.y)
        column = self.results.identify_column(event.x)
        if not row or column != "#1":
            return
        index = int(row)
        item = self.found[index]
        item["selected"] = not item.get("selected")
        self._refresh_results()
        self.results.selection_set(row)
        return "break"

    def _check_all(self, selected: bool):
        for item in self.found:
            item["selected"] = selected
        self._refresh_results()

    def _scan(self):
        url = self.url.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showerror("Site grabber", "Enter a http(s) page URL.", parent=self)
            return
        try:
            settings = self._settings()
        except ValueError:
            messagebox.showerror("Site grabber", "Page levels and maximum files must be numbers.",
                                 parent=self)
            return
        self.found, self.visited = [], []
        self._refresh_results()
        self.progress.configure(text="Scanning…")
        self.scan_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        from core.grabber import GrabberScanner
        self._scanner = GrabberScanner(settings, lambda kind, value: self._events.put((kind, value)))
        self._scanner.start()
        self._pump()

    def _pump(self):
        self._pump_after = None
        try:
            while True:
                kind, value = self._events.get_nowait()
                if kind == "file":
                    self.found.append(value)
                    self._refresh_results()
                    self.progress.configure(text=f"Found {len(self.found)} file(s)…")
                elif kind == "page":
                    self.progress.configure(text=f"Scanning {value}")
                elif kind in ("error", "page_error"):
                    self.progress.configure(text=str(value))
                elif kind == "done":
                    self.visited = value.get("visited", self.visited)
                    self.progress.configure(
                        text=f"Found {len(self.found)} file(s) on {len(self.visited)} page(s).")
                    self._scan_finished()
                    return
        except queue.Empty:
            pass
        if self.winfo_exists() and self._scanner and self._scanner.is_alive():
            self._pump_after = self.after(100, self._pump)

    def _scan_finished(self):
        self.scan_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self._scanner = None

    def _stop_scan(self):
        if self._scanner:
            self._scanner.cancel()
            self.progress.configure(text="Stopping…")

    def _save_project(self):
        name = self.project_name.get().strip()
        if not name:
            messagebox.showerror("Site grabber", "Enter a project name.", parent=self)
            return
        self._save(name)
        messagebox.showinfo("Site grabber", f"Project “{name}” saved.", parent=self)

    def _save(self, name: str):
        engine = getattr(self.master, "engine", None)
        if engine and hasattr(engine, "save_grabber_project"):
            engine.save_grabber_project(name, self._settings(), self.found, self.visited)

    def _ok(self):
        self.selected_items = [item for item in self.found if item.get("selected")] or list(self.found)
        self.result = [item["url"] for item in self.selected_items]
        name = self.project_name.get().strip()
        if name and self.found:
            self._save(name)
        if self._pump_after:
            try:
                self.after_cancel(self._pump_after)
            except tk.TclError:
                pass
        self.destroy()

    def destroy(self):
        if self._scanner:
            self._scanner.cancel()
        if self._pump_after:
            try:
                self.after_cancel(self._pump_after)
            except tk.TclError:
                pass
        super().destroy()


class DropTarget(tk.Toplevel):
    """Small always-visible window where links can be pasted for downloading."""

    def __init__(self, master):
        super().__init__(master)
        self.withdraw()
        self.result = None
        self.title("MyDM drop target")
        self.configure(bg=BG)
        self.attributes("-topmost", True)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Paste or type download links (one per line):").pack(anchor="w")
        self.text = tk.Text(frame, height=6, width=48)
        self.text.pack(fill="both", expand=True, pady=(4, 8))
        ttk.Button(frame, text="Add downloads", style="Accent.TButton",
                   command=self._ok).pack(side="right")
        self.text.focus_set()
        center_dialog(self, master)

    def _ok(self):
        self.result = [line.strip() for line in self.text.get("1.0", "end").splitlines()
                       if line.strip().startswith(("http://", "https://"))]
        self.destroy()
