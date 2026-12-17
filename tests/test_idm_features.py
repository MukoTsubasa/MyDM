"""Regressions for the IDM-style menus, policy and Options features."""

import json
import os
import socket
import sys
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

from app import dialogs, main
from app.ipc import IPCServer
from core import network
from core.credentials import decrypt, encrypt, find_login, make_blob
from core.policy import DEFAULT_EXTENSIONS, allowed, threads_for_host


class PolicyTests(unittest.TestCase):
    def test_extension_site_and_url_filters(self):
        config = {"allowed_extensions": "mp4 zip", "blocked_sites": "*.bad.test",
                  "blocked_urls": "https://blocked.test/*"}
        self.assertTrue(allowed(config, "https://cdn.test/movie.mp4")[0])
        self.assertFalse(allowed(config, "https://cdn.test/doc.pdf")[0])
        self.assertFalse(allowed(config, "https://x.bad.test/f.mp4")[0])
        self.assertFalse(allowed(config, "https://blocked.test/path")[0])
        self.assertFalse(allowed(config, "ftp://cdn.test/movie.mp4")[0])

    def test_default_extensions_are_not_empty(self):
        self.assertIn("mp4", DEFAULT_EXTENSIONS.split())

    def test_per_host_thread_override(self):
        config = {"host_threads": {"*.slow.test": 2, "fast.test": 12}}
        self.assertEqual(threads_for_host(config, "https://cdn.slow.test/a", 8), 2)
        self.assertEqual(threads_for_host(config, "https://fast.test/a", 8), 12)
        self.assertEqual(threads_for_host(config, "https://other.test/a", 8), 8)


class CredentialTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_blob_round_trip_and_url_matching(self):
        blob = make_blob("alice", "s3cret")
        self.assertIsNotNone(blob)
        self.assertNotIn("s3cret", blob)
        logins = [{"url": "https://site.test/files/", "user": "alice", "blob": blob}]
        self.assertEqual(find_login(logins, "https://site.test/files/movie.mp4"),
                         ("alice", "s3cret"))
        self.assertIsNone(find_login(logins, "https://other.test/files/movie.mp4"))
        self.assertIsNone(find_login(logins, "http://site.test/files/movie.mp4"))
        self.assertIsNone(find_login(logins, "https://site.test:8443/files/movie.mp4"))
        self.assertEqual(decrypt(blob), "alice\ns3cret")


class ProxyTests(unittest.TestCase):
    def tearDown(self):
        network.configure_proxy("")

    def test_proxy_installed_and_cleared(self):
        import urllib.request
        network.configure_proxy("http://proxy.test:8080", "localhost;*.internal.test")
        opener = urllib.request._opener
        proxy_handler = next(h for h in opener.handlers
                             if isinstance(h, urllib.request.ProxyHandler))
        self.assertEqual(proxy_handler.proxies["https"], "http://proxy.test:8080")
        request = urllib.request.Request("http://localhost/x")
        self.assertEqual(proxy_handler.proxy_open(request, "http://proxy.test:8080", "http"),
                         None)
        network.configure_proxy("")
        opener = urllib.request._opener
        handlers = [h for h in opener.handlers
                    if isinstance(h, urllib.request.ProxyHandler)]
        self.assertTrue(all(not getattr(h, "proxies", {}) for h in handlers))


class IPCPolicyTests(unittest.TestCase):
    def setUp(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.engine = SimpleNamespace(
            list_tasks=lambda **kwargs: [], queues={"Default": 3}, threads=3,
            rate_limiter=SimpleNamespace(global_bucket=SimpleNamespace(rate=0)),
            set_global_speed=lambda _rate: None,
            create_queue=lambda *_args: None,
            control=lambda *_args, **_kwargs: True,
            category_router=SimpleNamespace(rules=[]),
            add=lambda **_kwargs: SimpleNamespace(id="new", filename="file.mp4"),
        )
        self.server = IPCServer(
            self.engine, port=self.port,
            config={"allowed_extensions": "mp4", "blocked_sites": "*.blocked.test"})
        self.assertTrue(self.server.start())

    def tearDown(self):
        self.server.stop()

    def _post(self, path, payload):
        request = urllib.request.Request(
            f"{self.server.address}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_enqueue_rejects_disallowed_capture(self):
        status, body = self._post("/enqueue", {"url": "https://x.test/file.pdf"})
        self.assertEqual(status, 403)
        self.assertFalse(body["ok"])
        status, body = self._post("/enqueue", {"url": "https://x.blocked.test/a.mp4"})
        self.assertEqual(status, 403)

    def test_config_endpoint_exposes_policy(self):
        with urllib.request.urlopen(f"{self.server.address}/config", timeout=5) as response:
            data = json.load(response)
        self.assertEqual(data["allowed_extensions"], "mp4")

    def test_config_endpoint_does_not_expose_private_settings(self):
        self.server.config.update({
            "site_logins": [{"blob": "secret"}],
            "proxy_url": "http://user:password@host:8080",
            "download_dir": r"C:\private",
        })
        with urllib.request.urlopen(f"{self.server.address}/config", timeout=5) as response:
            data = json.load(response)
        self.assertNotIn("site_logins", data)
        self.assertNotIn("proxy_url", data)
        self.assertNotIn("download_dir", data)

    def test_status_endpoint_redacts_signed_urls_and_paths(self):
        self.engine.list_tasks = lambda **kwargs: [{
            "id": "1", "filename": "file.mp4", "progress": 0.5,
            "status": "downloading", "url": "https://x.test/?token=secret",
            "source_url": "https://private.test", "path": r"C:\private\file.mp4",
        }]
        with urllib.request.urlopen(f"{self.server.address}/status", timeout=5) as response:
            data = json.load(response)
        self.assertEqual(data["tasks"][0]["filename"], "file.mp4")
        self.assertNotIn("url", data["tasks"][0])
        self.assertNotIn("path", data["tasks"][0])
        self.assertNotIn("download_dir", data["config"])

    def test_hostile_origin_is_rejected(self):
        request = urllib.request.Request(
            f"{self.server.address}/enqueue",
            data=json.dumps({"url": "https://x.test/a.mp4"}).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": "https://evil.test"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 403)

    def test_extension_origin_is_allowed_and_reflected(self):
        request = urllib.request.Request(
            f"{self.server.address}/enqueue",
            data=json.dumps({"url": "https://x.test/a.mp4"}).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": "chrome-extension://abcdefghijklmnop"})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("Access-Control-Allow-Origin"),
                             "chrome-extension://abcdefghijklmnop")

    def test_rebinding_host_is_rejected(self):
        request = urllib.request.Request(
            f"{self.server.address}/config", headers={"Host": "evil.test"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 403)

    def test_oversized_body_is_rejected(self):
        status, body = self._post("/enqueue", {
            "url": "https://x.test/a.mp4", "filename": "x" * 300000})
        self.assertEqual(status, 413)
        self.assertFalse(body["ok"])

    def test_probe_rejects_private_and_reserved_urls(self):
        for url in ("http://127.0.0.1:20260/status", "http://localhost/a",
                    "http://10.0.0.1/file", "file:///C:/secret"):
            status, body = self._post("/probe", {"urls": [url]})
            self.assertEqual(status, 200)
            self.assertEqual(body["sizes"], {})

    def test_sync_exposes_only_capture_policy(self):
        with urllib.request.urlopen(f"{self.server.address}/sync", timeout=5) as response:
            data = json.load(response)
        self.assertTrue(data["enabled"])
        self.assertNotIn("site_logins", data)
        self.assertNotIn("proxy_url", data)
        self.assertNotIn("download_dir", data)

    def test_file_info_acks_display_only(self):
        status, body = self._post("/file-info", {
            "url": "https://x.test/a.mp4", "filename": "a.mp4"})
        self.assertEqual(status, 200)
        self.assertTrue(body["accepted_for_display"])
        self.assertFalse(body["download_persisted"])

    def test_capture_headers_are_sanitized_before_enqueue(self):
        seen = {}

        def add(**kwargs):
            seen.update(kwargs)
            return SimpleNamespace(id="new", filename="file.mp4")

        self.engine.add = add
        status, _ = self._post("/enqueue", {
            "url": "https://x.test/a.mp4", "filename": "a.mp4",
            "captureId": "cap-1", "observed": True,
            "requestHeaders": {
                "User-Agent": "browser", "Cookie": "session=secret",
                "Authorization": "Bearer secret", "Referer": "https://x.test/"},
            "cookies": "cdn=token",
        })
        self.assertEqual(status, 200)
        self.assertEqual(seen["capture_id"], "cap-1")
        self.assertNotIn("session=secret", str(seen["headers"]))
        self.assertNotIn("Authorization", seen["headers"])
        self.assertEqual(seen["headers"]["Cookie"], "cdn=token")

    def test_enqueue_is_idempotent_by_capture_id(self):
        calls = []

        def add(**kwargs):
            calls.append(kwargs.get("capture_id"))
            return SimpleNamespace(id="new", filename="file.mp4")

        self.engine.add = add
        payload = {"url": "https://x.test/a.mp4", "filename": "a.mp4",
                   "captureId": "same-download"}
        self._post("/enqueue", payload)
        self._post("/enqueue", payload)  # native -> HTTP retry of one capture
        self.assertEqual(calls, ["same-download", "same-download"])


class GuiFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(f"no display: {exc}")
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(main, "load_config", return_value={
                "download_dir": self.tmp.name, "threads": 2, "max_concurrent": 2,
                "port": 20260, "global_speed": 0, "temp_dir": self.tmp.name,
                "show_completion_notification": True, "allowed_extensions": "mp4 zip",
                "queues": {"Default": 2, "Nightly": 1},
            }),
            patch.object(main, "save_config", return_value=True),
            patch.object(main, "DownloadEngine", self._engine_factory),
            patch.object(main, "IPCServer", lambda *a, **k: SimpleNamespace(
                start=lambda: True, stop=lambda: None, address="test")),
        ]
        for item in self.patches:
            item.start()
        self.app = main.App(self.root)

    def tearDown(self):
        # Keep the shared Tk root alive; App.on_close destroys its root.
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    @staticmethod
    def _engine_factory(**kwargs):
        engine = SimpleNamespace(
            dest_dir=kwargs["dest_dir"], temp_dir=kwargs.get("temp_dir", ""),
            threads=kwargs.get("threads", 2), site_logins=[], host_threads={},
            ignore_last_modified=False, use_server_date=False,
            queues=dict(kwargs.get("queue_limits") or {"Default": 2}),
            rate_limiter=SimpleNamespace(
                global_bucket=SimpleNamespace(rate=0),
                set_global=lambda _r: None),
            category_router=SimpleNamespace(
                rules=[], base_dir=kwargs["dest_dir"]),
            tasks=[], added=[],
        )
        engine.list_tasks = lambda **kwargs: []
        engine.get_task = lambda _id: None
        engine.shutdown = lambda: None
        engine.set_global_speed = lambda rate: setattr(
            engine.rate_limiter.global_bucket, "rate", rate)
        engine.destination_for = lambda name, category="General", url="": (
            os.path.join(engine.dest_dir, "Video"), "Video")
        engine.add = lambda url, **options: engine.added.append(
            dict(url=url, **options)) or SimpleNamespace(
                id=f"id{len(engine.added)}", status="queued", _persist_job=lambda: None)
        return engine

    def _menu_labels(self, name):
        menu = self.app._make_menu(name)
        labels = []

        def walk(item):
            for index in range(int(item.index("end") or 0) + 1):
                kind = item.type(index)
                if kind == "separator":
                    continue
                labels.append(item.entrycget(index, "label"))
                if kind == "cascade":
                    walk(item.nametowidget(item.entrycget(index, "menu")))

        walk(menu)
        return labels

    def test_menus_expose_idm_commands(self):
        file_menu = self._menu_labels("File")
        self.assertIn("Redownload", file_menu)
        tasks = self._menu_labels("Tasks")
        for label in ("Add batch download…", "Add batch download from clipboard",
                      "Run site grabber…", "Show drop target", "Export", "Import"):
            self.assertIn(label, tasks)
        downloads = self._menu_labels("Downloads")
        for label in ("Find (Ctrl-F)", "Find Next (F3)", "Scheduler…",
                      "Queues…", "Start queue", "Stop queue", "Speed Limiter",
                      "Options…"):
            self.assertIn(label, downloads)
        view = self._menu_labels("View")
        for label in ("Arrange files", "Toolbar", "Customize columns…", "Font"):
            self.assertIn(label, view)

    def test_file_menu_redownload_state_for_selection(self):
        self.app._selected = "selected"
        for status, expected in (("completed", "normal"), ("paused", "normal"),
                                 ("error", "normal"), ("canceled", "normal"),
                                 ("downloading", "disabled")):
            with self.subTest(status=status), patch.object(
                    self.app.engine, "get_task",
                    return_value=SimpleNamespace(status=status)):
                menu = self.app._make_menu("File")
                self.assertEqual(menu.entrycget("Redownload", "state"), expected)
                menu.destroy()
        self.app._selected = None
        menu = self.app._make_menu("File")
        self.assertEqual(menu.entrycget("Redownload", "state"), "disabled")
        menu.destroy()

    def test_batch_dialog_parses_pattern_and_list(self):
        dialog = dialogs.BatchDialog(self.root, self.app.config, ["Default"])
        dialog.pattern.insert(0, "https://x.test/f{#}.mp4")
        dialog.first.set("1")
        dialog.last.set("3")
        dialog._ok()
        self.assertEqual(len(dialog.result["urls"]), 3)
        self.assertEqual(dialog.result["urls"][-1], "https://x.test/f3.mp4")

    def test_sorting_and_find_select_matching_row(self):
        self.app.engine.list_tasks = lambda **kwargs: [
            {"id": "a", "url": "https://x.test/a", "filename": "apple.mp4",
             "status": "completed", "size": 10, "downloaded": 10, "progress": 1.0,
             "speed": 0, "eta": 0, "threads": 1, "ranges": True, "segments": [],
             "category": "Video", "error": "", "error_code": "", "started_at": None,
             "created_at": 1, "description": ""},
            {"id": "b", "url": "https://x.test/b", "filename": "banana.zip",
             "status": "paused", "size": 20, "downloaded": 10, "progress": 0.5,
             "speed": 0, "eta": 0, "threads": 1, "ranges": True, "segments": [],
             "category": "Compressed", "error": "", "error_code": "",
             "started_at": None, "created_at": 2, "description": ""},
        ]
        self.app._refresh_once()
        self.app._sort_by("name")
        self.assertEqual(self.app.config["sort_column"], "name")
        self.app._find_term = "banana"
        self.app.find_next()
        self.assertEqual(self.app._selected, "b")
        self.app._sort_by("name")
        self.assertEqual(self.app.tree.item(self.app.tree.get_children()[0], "values")[1],
                         "apple.mp4")
        children = self.app.tree.get_children()
        self.app.tree.move(children[1], "", 0)
        self.app._refresh_once()
        self.assertEqual(self.app.tree.get_children(), children)

    def test_export_import_round_trip(self):
        path = os.path.join(self.tmp.name, "jobs.json")
        self.app.engine.list_tasks = lambda **kwargs: [{
            "url": "https://x.test/a.mp4", "filename": "a.mp4",
            "category": "Video", "description": "note", "dest_dir": self.tmp.name,
            "source_url": "", "queue": "Default"}]
        with patch.object(main.filedialog, "asksaveasfilename", return_value=path):
            self.app.export_jobs("json")
        self.assertTrue(os.path.isfile(path))
        with patch.object(main.filedialog, "askopenfilename", return_value=path):
            self.app.import_jobs("json")
        self.assertEqual(self.app.engine.added[-1]["filename"], "a.mp4")

    def test_hidden_file_info_keeps_capture_headers_and_category_folder(self):
        self.app.config["show_file_info"] = False
        self.app.config["progress_view"] = "none"
        with patch.object(self.app.engine, "request_resume", create=True) as resume:
            self.app.show_file_info({
                "url": "https://x.test/movie.mp4", "filename": "movie.mp4",
                "headers": {"User-Agent": "Browser/1"},
                "cookies": "session=abc", "category": "Video",
            })
        resume.assert_called_once_with("id1")
        added = self.app.engine.added[-1]
        self.assertEqual(added["dest_dir"], os.path.join(self.tmp.name, "Video"))
        self.assertEqual(added["headers"]["User-Agent"], "Browser/1")
        self.assertEqual(added["headers"]["Cookie"], "session=abc")

    def test_scheduler_applies_persisted_time_and_queue(self):
        task = SimpleNamespace(scheduled_start=None, queue_name="Default",
                               status="paused", _persist_job=lambda: None)
        result = {"id": "task1", "scheduled_start": 1893456000.0,
                  "queue_name": "Nightly"}

        class FakeDialog:
            def __init__(self, *_args, **_kwargs):
                self.result = dict(result)

        with patch.object(dialogs, "SchedulerDialog", FakeDialog), \
             patch.object(self.root, "wait_window"), \
             patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.messagebox, "showinfo"):
            self.app.scheduler()
        self.assertEqual(task.scheduled_start, result["scheduled_start"])
        self.assertEqual(task.queue_name, "Nightly")
        self.assertEqual(task.status, "queued")

    def test_columns_dialog_returns_visible_order_and_widths(self):
        dialog = dialogs.ColumnsDialog(
            self.root, ["name", "size", "status"], main.HEADINGS,
            {"name": 150, "size": 65, "status": 60}, ["name", "size", "status"])
        dialog.list.selection_set(0)
        dialog._toggle()          # hide name
        dialog._set_width()       # width of hidden name
        dialog._ok()
        order, widths = dialog.result
        self.assertNotIn("name", order)
        self.assertIn("size", widths)

    def test_options_dialog_builds_all_tabs(self):
        dialog = dialogs.OptionsDialog(self.root, dict(self.app.config))
        self.assertEqual(len(dialog._notebook.tabs()), 8)
        dialog.destroy()

    def test_queue_manager_updates_engine_queues(self):
        dialog = dialogs.QueueDialog(self.root, dict(self.app.engine.queues))
        dialog.name.set("Weekend")
        dialog.limit.set("4")
        dialog._add()
        dialog._ok()
        with patch.object(dialogs, "QueueDialog", return_value=dialog), \
             patch.object(self.root, "wait_window"), \
             patch.object(main, "save_config"):
            self.app.manage_queues()
        self.assertEqual(self.app.engine.queues["Weekend"], 4)
        self.assertEqual(self.app.config["queues"]["Weekend"], 4)

    def test_options_dialog_ok_merges_all_settings(self):
        dialog = dialogs.OptionsDialog(self.root, dict(self.app.config))
        dialog.threads.set("12")
        dialog.blocked_sites.set("*.bad.test")
        dialog.sound_complete.set(os.path.join(self.tmp.name, "done.wav"))
        with patch.object(dialog, "_set_startup", return_value=True):
            dialog._ok()
        self.assertEqual(dialog.result["threads"], 12)
        self.assertEqual(dialog.result["blocked_sites"], "*.bad.test")
        self.assertEqual(dialog.result["sounds"]["completed"],
                         os.path.join(self.tmp.name, "done.wav"))
        self.assertEqual(len(dialog.result["host_threads"]), 0)

    def test_options_invalid_numeric_input_keeps_dialog_open(self):
        dialog = dialogs.OptionsDialog(self.root, dict(self.app.config))
        dialog.threads.set("not a number")
        with patch.object(dialogs.messagebox, "showerror") as error:
            dialog._ok()
        error.assert_called_once()
        self.assertTrue(dialog.winfo_exists())
        dialog.destroy()

    def test_drop_target_collects_pasted_links(self):
        target = dialogs.DropTarget(self.root)
        target.text.insert("1.0", "https://x.test/a.mp4\nhttps://x.test/b.zip")
        target._ok()
        self.assertEqual(target.result,
                         ["https://x.test/a.mp4", "https://x.test/b.zip"])

    def test_toolbar_size_setting_applies(self):
        with patch.object(main, "save_config"):
            self.app._toolbar_size(0.85)
        self.assertLess(self.app._toolbar_cells[0].cget("width"), 88)

    def test_choose_font_dialog_updates_style(self):
        class FakeDialog:
            def __init__(self, *_args, **_kwargs):
                self.result = {"family": "Arial", "size": 10}

        with patch.object(dialogs, "FontDialog", FakeDialog), \
             patch.object(self.root, "wait_window"), \
             patch.object(main, "save_config"):
            self.app.choose_font()
        self.assertEqual(self.app.config["ui_font"], {"family": "Arial", "size": 10})

    def test_font_dialog_validates_point_size(self):
        dialog = dialogs.FontDialog(self.root, "Arial", 9)
        dialog.size.set("wrong")
        with patch.object(dialogs.messagebox, "showerror") as error:
            dialog._ok()
        error.assert_called_once()
        self.assertTrue(dialog.winfo_exists())
        dialog.destroy()

    def test_categories_toggle_and_speed_limiter(self):
        self.assertTrue(self.app.sidebar.winfo_manager() == "pack")
        with patch.object(main, "save_config"):
            self.app.toggle_categories()
            self.assertFalse(self.app.sidebar.winfo_manager() == "pack")
            self.app.toggle_categories()
            self.app._speed_limiter(True)
        self.assertEqual(self.app.engine.rate_limiter.global_bucket.rate, 0)


if __name__ == "__main__":
    unittest.main()
