"""Tk refresh regressions; skipped when no graphical display is available."""

import base64
import queue
import tempfile
import gc
import os
import sys
import tkinter as tk
from tkinter import ttk, font as tkfont
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app import dialogs, main, window
from core import DownloadEngine


class FakeEngine:
    def __init__(self, **_kwargs):
        self.jobs = [
            {"id": "old", "url": "https://test/old", "filename": "old.bin",
             "status": "completed", "size": 100, "downloaded": 100,
             "progress": 1.0, "speed": 0, "eta": 0, "threads": 2, "ranges": True,
             "segments": [], "category": "General", "error": "",
             "error_code": "", "started_at": None, "created_at": 1},
            {"id": "new", "url": "https://test/new", "filename": "new.bin",
             "status": "downloading", "size": 100, "downloaded": 50,
             "progress": 0.5, "speed": 10, "eta": 5, "threads": 2, "ranges": True,
             "segments": [], "category": "General", "error": "",
             "error_code": "", "started_at": None, "created_at": 2},
        ]
        self.queues = {"Default": 2}
        self.rate_limiter = SimpleNamespace(global_bucket=SimpleNamespace(rate=0))
        self.category_router = SimpleNamespace(rules=[], base_dir="")
        self.tasks = []

    def set_global_speed(self, _rate):
        pass

    def list_tasks(self, *, segments=True):
        return [dict(job) for job in self.jobs]

    def get_task(self, task_id):
        job = next((j for j in self.jobs if j["id"] == task_id), None)
        return SimpleNamespace(**job) if job else None

    def shutdown(self):
        pass


class FakeIPC:
    address = "test"

    def __init__(self, *_args, **_kwargs):
        pass

    def start(self):
        return True

    def stop(self):
        pass


class GuiTests(unittest.TestCase):
    @staticmethod
    def button_with_text(parent, text):
        for child in parent.winfo_children():
            if isinstance(child, ttk.Button) and child.cget("text") == text:
                return child
            found = GuiTests.button_with_text(child, text)
            if found:
                return found
        return None

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no graphical display: {exc}")
        self.root.withdraw()
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(main, "load_config", return_value={
                "download_dir": self.tmp.name, "threads": 2, "max_concurrent": 2,
                "port": 20260, "global_speed": 0,
                "temp_dir": self.tmp.name,
                "show_completion_notification": True,
            }),
            patch.object(main, "save_config", return_value=True),
            patch.object(main, "DownloadEngine", FakeEngine),
            patch.object(main, "IPCServer", FakeIPC),
            patch.object(main, "TrayIcon", side_effect=lambda: SimpleNamespace(
                events=queue.Queue(), _hwnd=1, start=lambda: True, stop=lambda: None)),
        ]
        for item in self.patches:
            item.start()
        self.app = main.App(self.root)

    def tearDown(self):
        if hasattr(self, "app"):
            self.app._icons.clear()
            self.app._shell_icons.clear()
            self.app._row_icons.clear()
            self.app.on_close()
            self.app = None
            self.root = None
            gc.collect()
            for item in reversed(self.patches):
                item.stop()
            self.tmp.cleanup()

    def test_completion_updates_row_and_notifies_only_on_transition(self):
        shown = []
        with patch.object(main, "DownloadCompleteWindow",
                          side_effect=lambda _root, _app, data: shown.append(data["id"])):
            self.app._refresh_once()
            self.assertEqual(shown, [])
            self.app.engine.jobs[1].update(status="completed", downloaded=100,
                                           progress=1.0, speed=0)
            self.app._refresh_once()
            self.app._refresh_once()
        self.assertEqual(shown, ["new"])
        values = self.app.tree.item(self.app._rows["new"], "values")
        self.assertEqual(values[3], "completed")
        self.assertEqual(values[4], "")
        self.assertEqual(values[5], "")
        self.assertEqual(values[7], "")
        self.assertEqual(len(self.app.tree.get_children()), 2)

    def test_progress_dialog_closes_when_download_completes(self):
        with patch.object(main, "DownloadCompleteWindow"):
            dialog = main.DownloadProgressDialog(self.root, self.app, "new")
            self.app._progress_dialogs["new"] = dialog
            self.app.engine.jobs[1].update(status="completed", downloaded=100,
                                           progress=1.0, speed=0)
            self.app._refresh_once()
            self.root.update_idletasks()
            self.assertNotIn("new", self.app._progress_dialogs)
            self.assertFalse(dialog.winfo_exists())

    def test_open_progress_dialog_surfaces_new_window(self):
        task = self.app.engine.get_task("new")
        task.to_dict = lambda: self.app.engine.jobs[1]
        with patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.DownloadProgressDialog, "deiconify") as deiconify, \
             patch.object(main.DownloadProgressDialog, "lift") as lift, \
             patch.object(main.DownloadProgressDialog, "focus_force") as focus:
            self.app.open_progress_dialog("new")
        dialog = self.app._progress_dialogs["new"]
        try:
            self.assertGreaterEqual(deiconify.call_count, 1)
            self.assertGreaterEqual(lift.call_count, 1)
            self.assertGreaterEqual(focus.call_count, 1)
        finally:
            dialog.destroy()
            self.app._progress_dialogs.pop("new", None)

    def test_progress_dialog_stays_in_sync_with_main_list(self):
        job = self.app.engine.jobs[1]
        job.update(status="downloading", progress=0.75, speed=1024, eta=10)
        task = SimpleNamespace(id="new", to_dict=lambda: dict(
            job, segments=job.get("segments", [])))
        dialog = main.DownloadProgressDialog(self.root, self.app, "new")
        self.app._progress_dialogs["new"] = dialog
        try:
            without_segments = []
            for item in self.app.engine.list_tasks():
                item.pop("segments", None)
                without_segments.append(item)
            with patch.object(self.app.engine, "list_tasks",
                              return_value=without_segments), \
                 patch.object(self.app.engine, "get_task", return_value=task):
                self.app._refresh_once()
            self.assertEqual(dialog.status_var.get(), "Receiving data... (75.00%)")
            self.assertAlmostEqual(float(dialog.progress["value"]), 75.0, places=2)
            self.assertEqual(dialog.pause_btn.cget("text"), "Pause")
        finally:
            dialog.destroy()
            self.app._progress_dialogs.pop("new", None)

    def test_progress_dialog_closes_and_shows_download_error(self):
        job = self.app.engine.jobs[1]
        job.update(status="error", error="HTTP 403")
        dialog = main.DownloadProgressDialog(self.root, self.app, "new")
        self.app._progress_dialogs["new"] = dialog
        with patch.object(self.app, "_show_download_error") as notify:
            self.app._refresh_once()
        self.assertFalse(dialog.winfo_exists())
        self.assertNotIn("new", self.app._progress_dialogs)
        notify.assert_called_once()

    def test_failed_resume_prompts_for_refresh_once(self):
        task = SimpleNamespace(id="new", source_url="https://test/page")
        self.app._resumed_for_error.add("new")
        with patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.messagebox, "askyesno", return_value=True) as question, \
             patch.object(self.app, "refresh_link") as refresh:
            self.app._show_download_error("new", {
                "filename": "file.bin", "error": "Expired address"})
            self.app._show_download_error("new", {
                "filename": "file.bin", "error": "Expired address"})
        question.assert_called_once()
        refresh.assert_called_once_with("new")

    def test_extension_refresh_exact_and_mismatch_decisions(self):
        from app.refresh_wait import RefreshWait

        task = SimpleNamespace(
            id="old", filename="old.bin", requested_filename="old.bin",
            total_size=100, source_url="https://test/page", status="error",
            error="expired", error_code="NEEDS_REFRESH",
            refresh_url=MagicMock())
        capture = {
            "url": "https://test/new", "tabUrl": "https://test/page",
            "filename": "old.bin", "fileSize": 100,
            "requestHeaders": {}, "referer": "https://test/page",
        }
        window = SimpleNamespace(winfo_exists=lambda: True, destroy=MagicMock())
        self.app._refresh_wait = RefreshWait(task)
        self.app._refresh_window = window
        self.assertIs(self.app._offer_refresh_capture(capture), task)
        with patch.object(self.app.engine, "request_resume", create=True,
                          return_value=True) as resume, \
             patch.object(self.app.engine, "start_requested", create=True) as start, \
             patch.object(self.app, "open_progress_dialog") as progress, \
             patch.object(main.messagebox, "askyesno") as ask:
            self.app._process_refresh_offers()
        ask.assert_not_called()
        task.refresh_url.assert_called_once_with(capture["url"], {
            "Referer": capture["referer"]})
        self.assertEqual(task.requested_filename, "old.bin")
        resume.assert_called_once_with("old")
        start.assert_called_once_with("old")
        progress.assert_called_once_with("old")
        self.assertIsNone(self.app._refresh_wait)
        window.destroy.assert_called_once()

        self.app._refresh_wait = RefreshWait(task)
        self.app._refresh_window = window
        other = dict(capture, filename="different.bin")
        self.app._offer_refresh_capture(other)
        with patch.object(main.messagebox, "askyesno", return_value=False), \
             patch.object(self.app, "_separate_refresh_capture") as separate:
            self.app._process_refresh_offers()
        separate.assert_called_once_with(other, False)
        self.assertIsNotNone(self.app._refresh_wait)
        self.app._offer_refresh_capture(other, True)
        with patch.object(self.app, "_separate_refresh_capture") as released:
            self.app._stop_refresh_wait()
        released.assert_called_once_with(other, True)
        self.app._stop_refresh_wait()
        self.assertIsNone(self.app._offer_refresh_capture(capture))

    def test_refresh_address_opens_source_page_and_waits_for_extension(self):
        task = SimpleNamespace(
            id="old", status="error", source_url="https://test/watch",
            filename="movie.mp4")
        self.app._selected = "old"
        with patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.messagebox, "askokcancel", return_value=True), \
             patch.object(main, "RefreshWaitingWindow") as window, \
             patch.object(self.app, "_open", return_value=True) as browser:
            self.app.refresh_link()
            browser.assert_called_once_with("https://test/watch")
            window.assert_called_once()
        self.assertIs(self.app._refresh_wait.task, task)
        self.app._stop_refresh_wait()

    def test_refresh_action_excludes_running_downloads(self):
        class Menu:
            enabled = None

            def __init__(self, *_args, **_kwargs):
                pass

            def add_command(self, **kwargs):
                if kwargs.get("label") == "Refresh download address":
                    Menu.enabled = kwargs["state"]

            def add_separator(self):
                pass

            def add_cascade(self, **_kwargs):
                pass

            def tk_popup(self, *_args):
                pass

        self.app._refresh_once()
        iid = self.app._rows["new"]
        for status, expected in (("error", "normal"), ("paused", "normal"),
                                 ("queued", "disabled"), ("canceled", "normal"),
                                 ("downloading", "disabled"),
                                 ("completed", "disabled")):
            with self.subTest(status=status):
                self.app.engine.jobs[1]["status"] = status
                with patch.object(self.app.tree, "identify_row", return_value=iid), \
                     patch.object(main.tk, "Menu", Menu):
                    self.app._context_menu(
                        SimpleNamespace(y=0, x_root=0, y_root=0))
                self.assertEqual(Menu.enabled, expected)

    def test_completed_row_drag_exposes_file_and_records_explorer_move(self):
        self.app._refresh_once()
        source = os.path.join(self.tmp.name, "old.bin")
        target = os.path.join(self.tmp.name, "moved.bin")
        with open(source, "wb") as output:
            output.write(b"test")
        task = SimpleNamespace(id="old", status="completed", final_path=source,
                               filename="old.bin", adopt_moved_file=MagicMock())
        tree = self.app.tree
        row = self.app._rows["old"]
        event = SimpleNamespace(widget=tree, y_root=tree.winfo_rooty())
        with patch.object(tree, "identify_row", return_value=row), \
             patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(self.app, "_output_path", return_value=source):
            drag = self.app._file_drag_init(event)
            self.assertEqual(drag[2], (source,))
            os.replace(source, target)
            self.app._file_drag_end(None)
        task.adopt_moved_file.assert_called_once_with(source, target)

    def test_missing_completed_file_can_be_relinked_after_cross_volume_move(self):
        old = os.path.join(self.tmp.name, "missing.bin")
        moved = os.path.join(self.tmp.name, "found.bin")
        with open(moved, "wb") as output:
            output.write(b"found")
        task = SimpleNamespace(
            id="old", status="completed", final_path=old, filename="missing.bin",
            dest_dir=self.tmp.name, total_size=5, adopt_moved_file=MagicMock())
        with patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.filedialog, "askopenfilename", return_value=moved):
            self.assertTrue(self.app._move_rename("old"))
        task.adopt_moved_file.assert_called_once_with(old, moved)

    def test_refresh_accepts_entered_page_and_ignores_active_download(self):
        task = SimpleNamespace(
            id="new", status="error", source_url="", filename="file.bin",
            headers={}, _persist_job=MagicMock())
        with patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.simpledialog, "askstring",
                          return_value="https://test/original") as page, \
             patch.object(main.messagebox, "askokcancel", return_value=True), \
             patch.object(main, "RefreshWaitingWindow") as window, \
             patch.object(self.app, "_open", return_value=True):
            self.app.refresh_link("new")
        page.assert_called_once()
        self.assertEqual(task.source_url, "https://test/original")
        self.assertIs(self.app._refresh_wait.task, task)
        self.app._stop_refresh_wait()

        active = SimpleNamespace(id="active", status="downloading")
        with patch.object(self.app.engine, "get_task", return_value=active), \
             patch.object(main.messagebox, "askokcancel") as confirm:
            self.app.refresh_link("active")
        confirm.assert_not_called()

    def test_add_url_pasted_link_can_satisfy_refresh_wait(self):
        from app.refresh_wait import RefreshWait

        task = SimpleNamespace(
            id="old", filename="new.bin", total_size=100,
            source_url="https://test/watch", status="error",
            requested_filename="new.bin", refresh_url=MagicMock(),
            error="expired", error_code="NEEDS_REFRESH", resume=MagicMock())
        self.app._refresh_wait = RefreshWait(task)
        self.app._refresh_window = SimpleNamespace(
            winfo_exists=lambda: True, destroy=MagicMock())
        dialog = main.AddUrlDialog(
            self.root, self.app.config, ["Default"],
            refresh_capture=self.app._offer_refresh_capture)
        try:
            dialog.url.insert(0, "https://test/new-link")
            dialog.name.insert(0, "new.bin")
            dialog._preview_results.put(
                (dialog._preview_token, "https://test/new-link", "new.bin", 100))
            dialog._show_preview()
            dialog._ok()
            self.assertTrue(dialog.result["refresh_claim"])
            with patch.object(self.app.engine, "get_task", return_value=task), \
                 patch.object(self.app.engine, "request_resume", create=True,
                              return_value=True), \
                 patch.object(self.app.engine, "start_requested", create=True), \
                 patch.object(self.app, "open_progress_dialog"):
                self.app._refresh_once()
            task.refresh_url.assert_called_once()
            self.assertEqual(task.refresh_url.call_args.args[0],
                             "https://test/new-link")
            self.assertIsNone(self.app._refresh_wait)
        finally:
            self.app._stop_refresh_wait()

    def test_redownload_attempt_starts_and_prompts_refresh_if_it_fails(self):
        old = SimpleNamespace(
            id="old", status="error", url="https://test/expired",
            filename="old.bin", source_url="https://test/page", headers={},
            thread_count=8, queue_name="Default", dest_dir=self.tmp.name,
            category="General", speed_limit=0, checksum={}, description="")
        new = SimpleNamespace(id="retry")
        self.app._selected = "old"
        with patch.object(self.app.engine, "get_task", return_value=old), \
             patch.object(self.app.engine, "control", create=True), \
             patch.object(self.app.engine, "add", create=True, return_value=new), \
             patch.object(self.app.engine, "request_resume", create=True,
                          return_value=True) as resume, \
             patch.object(self.app.engine, "start_requested", create=True) as start, \
             patch.object(self.app, "open_progress_dialog"):
            self.app._redownload()
        self.assertIn("retry", self.app._resumed_for_error)
        resume.assert_called_once_with("retry")
        start.assert_called_once_with("retry")

    def test_progress_rows_stay_fixed_on_split_and_pause(self):
        dialog = main.DownloadProgressDialog(self.root, self.app, "new")
        data = self.app.engine.list_tasks()[1]
        data["segments"] = [
            {"index": 0, "start": 0, "end": 49, "current": 50, "status": "done"},
            {"index": 1, "start": 50, "end": 99, "current": 60, "status": "active"},
            {"index": 2, "start": 100, "end": 149, "current": 100, "status": "pending"},
        ]
        data["size"] = 150
        dialog.update_from(data)
        self.assertEqual(len(dialog.seg_tree.get_children()), 2)
        data["status"] = "paused"
        dialog.update_from(data)
        self.assertTrue(all(dialog.seg_tree.item(i, "values")[2] == "Disconnected"
                            for i in dialog.seg_tree.get_children()))
        dialog.destroy()

    def test_completed_context_menu_omits_resume(self):
        class Menu:
            all_labels = []

            def __init__(self, *_args, **_kwargs):
                pass

            def add_command(self, **kwargs):
                self.all_labels.append(kwargs["label"])

            def add_separator(self):
                pass

            def add_cascade(self, **_kwargs):
                pass

            def tk_popup(self, *_args):
                pass

        self.app._refresh_once()
        iid = self.app._rows["old"]
        event = SimpleNamespace(y=0, x_root=0, y_root=0)
        with patch.object(self.app.tree, "identify_row", return_value=iid), \
             patch.object(main.tk, "Menu", Menu):
            self.app._context_menu(event)
        self.assertNotIn("Resume Download", Menu.all_labels)

    def test_double_click_choice_is_an_action_not_immediate_open(self):
        with patch.object(main, "save_config"), \
             patch.object(self.app, "open_folder") as folder:
            self.app._set_double_click("folder")
            folder.assert_not_called()
            self.app._on_double_click()
            folder.assert_called_once()

    def test_completion_buttons_open_own_file_and_folder(self):
        import os

        path = os.path.join(self.tmp.name, "finished.bin")
        with open(path, "wb") as output:
            output.write(b"complete")
        data = dict(self.app.engine.jobs[0], path=path)
        self.app._selected = "new"   # selecting another job must not change the target
        opened = []
        with patch.object(self.app, "_open", side_effect=lambda p: opened.append(p) or True):
            popup = main.DownloadCompleteWindow(self.root, self.app, data)
            self.button_with_text(popup, "Open file").invoke()
            self.assertFalse(popup.winfo_exists())
            popup = main.DownloadCompleteWindow(self.root, self.app, data)
            self.button_with_text(popup, "Open folder").invoke()
            self.assertFalse(popup.winfo_exists())
        self.assertEqual(opened, [path, self.tmp.name])

    def test_failed_open_keeps_notification_and_reports_error(self):
        missing = self.tmp.name + "/missing.bin"
        data = dict(self.app.engine.jobs[0], path=missing)
        with patch.object(main.messagebox, "showerror") as error:
            popup = main.DownloadCompleteWindow(self.root, self.app, data)
            self.button_with_text(popup, "Open file").invoke()
            self.assertTrue(popup.winfo_exists())
            error.assert_called_once()
            popup.destroy()

    def test_windows_open_file_uses_default_not_open_with(self):
        import os

        path = os.path.join(self.tmp.name, "finished.bin")
        with open(path, "wb") as output:
            output.write(b"complete")
        with patch.object(main.sys, "platform", "win32"), \
             patch.object(main.os, "startfile", create=True) as start:
            self.assertTrue(self.app.open_file("old", path=path))
            start.assert_called_once_with(path)

    def test_close_minimizes_to_tray_and_restore_event(self):
        self.root.deiconify()
        self.app.minimize_to_tray()
        self.assertEqual(self.root.state(), "withdrawn")
        self.app._tray.events.put("restore")
        self.app._tray_events()
        self.assertNotEqual(self.root.state(), "withdrawn")

    def test_open_with_invokes_windows_picker(self):
        import os
        path = os.path.join(self.tmp.name, "finished.bin")
        with open(path, "wb") as output:
            output.write(b"ok")
        self.app._selected = "old"
        with patch.object(self.app, "_selected_task",
                          return_value=SimpleNamespace(final_path=path,
                                                       filename="finished.bin")), \
             patch.object(main.sys, "platform", "win32"), \
             patch("app.windows_icons.show_open_with") as picker:
            self.app._open_with()
        picker.assert_called_once_with(path, self.root.winfo_id())

    def test_category_folders_exist_and_file_info_uses_settings_folder(self):
        import os

        for name in ("Compressed", "Video", "Documents", "Music"):
            self.assertTrue(os.path.isdir(os.path.join(self.tmp.name, name)))
        config = dict(self.app.config, categories={
            "Video": {"folder": "Clips", "extensions": "mp4 mkv"}})
        with patch.object(main.FileInfoDialog, "_probe_size"):
            dialog = main.FileInfoDialog(self.root, config, {
                "filename": "clip.mp4", "url": "https://example.test/clip.mp4",
                "category": "Video"})
            try:
                self.assertEqual(dialog._folder(), os.path.join(self.tmp.name, "Clips"))
            finally:
                dialog.destroy()

    def test_start_download_leaves_stopped_default_queue_stopped(self):
        from unittest.mock import MagicMock

        self.app.config["show_file_info"] = False
        task = MagicMock(queue_name="Default", id="queued-1")
        self.app.engine.add = MagicMock(return_value=task)
        self.app.engine.destination_for = MagicMock(
            return_value=(self.tmp.name, "General"))
        self.app.engine.get_queue = MagicMock(return_value={"running": False})
        self.app.engine.request_resume = MagicMock(return_value=True)
        self.app.engine.start_queue = MagicMock()
        with patch.object(self.app, "_check_duplicate", return_value="next.bin"), \
             patch.object(self.app, "open_progress_dialog"):
            self.app.show_file_info({"url": "https://example.test/next.bin"})
        self.app.engine.request_resume.assert_called_once_with("queued-1")
        self.app.engine.start_queue.assert_not_called()

    def test_layout_keeps_primary_columns_at_narrow_width(self):
        self.app._layout_columns(SimpleNamespace(width=700))
        self.assertEqual(self.app._display_columns,
                         ("name", "size", "status", "eta", "rate", "date", "desc"))
        self.app._layout_columns(SimpleNamespace(width=490))
        self.assertEqual(self.app._display_columns,
                         ("name", "size", "status", "eta", "rate", "date", "desc"))
        self.app._layout_columns(SimpleNamespace(width=960))
        self.assertIn("desc", self.app._display_columns)
        self.assertIn("date", self.app._display_columns)
        self.app._layout_columns(SimpleNamespace(width=1100))
        self.assertIn("date", self.app._display_columns)

    def test_name_and_description_resize_like_other_columns(self):
        self.app._refresh_once()
        self.root.update_idletasks()
        self.assertEqual(self.app.tree.item(self.app._rows["old"], "values")[1],
                         "old.bin")
        self.assertEqual(self.app.tree.heading("#0")["text"], "File Name")
        self.assertEqual(self.app.tree.item(self.app._rows["old"], "text"),
                         "old.bin")
        self.assertEqual(self.app.tree.column("name", "width"), 0)
        self.assertEqual(self.app.tree.heading("desc")["text"], "Description")
        self.assertIn("name", self.app._display_columns)
        self.assertIn("desc", self.app._display_columns)
        self.assertEqual(self.app.tree["displaycolumns"][-1], "desc")
        self.assertNotIn("queue", self.app.tree["columns"])
        self.app.tree.xview_moveto(1.0)
        iid = self.app._rows["new"]
        self.app.tree.selection_set(iid)
        self.app._on_tree_select(SimpleNamespace(widget=self.app.tree))
        self.assertEqual(self.app.tree.selection(), (iid,))

    def test_row_separators_follow_visible_file_rows(self):
        self.root.deiconify()
        self.root.geometry("875x465")
        self.app._refresh_once()
        self.root.update()
        self.app._draw_row_lines()
        self.assertTrue(any(line.winfo_manager() == "place"
                            for line in self.app._row_lines))
        self.app.tree.yview_moveto(1)
        self.root.update()
        self.app._draw_row_lines()
        self.assertTrue(all(line.winfo_y() < self.app.tree.winfo_height()
                            for line in self.app._row_lines
                            if line.winfo_manager() == "place"))

    def test_all_columns_stay_in_viewport_with_horizontal_scroll(self):
        self.root.deiconify()
        self.root.geometry("620x400")
        self.root.update()
        tree = self.app.tree
        frame = tree.master
        self.assertLessEqual(tree.winfo_x() + tree.winfo_width(), frame.winfo_width())
        self.assertGreater(tree.xview()[1] - tree.xview()[0], 0)
        for column, width in (("#0", 260), ("desc", 210), ("size", 100)):
            tree.column(column, width=width)
        self.app._save_widths()
        self.assertEqual(self.app.config["column_widths"]["name"], 260)
        self.assertEqual(self.app.config["column_widths"]["desc"], 210)
        self.assertEqual(self.app.config["column_widths"]["size"], 100)
        self.assertFalse(hasattr(self.app, "name_grip"))
        self.assertFalse(hasattr(self.app, "desc_grip"))
        self.assertLessEqual(tree.winfo_x() + tree.winfo_width(), frame.winfo_width())

    def test_description_outer_edge_cannot_be_dragged_wider(self):
        self.root.deiconify()
        self.root.geometry("1100x465")
        self.root.update()
        tree = self.app.tree
        tree.xview_moveto(1.0)
        self.root.update()
        width = tree.column("desc", "width")
        edge = next((x for x in range(tree.winfo_width() - 2, 10, -1)
                     if tree.identify_region(x, 10) == "separator" and
                     tree.identify_column(x) ==
                     f"#{len(self.app._display_columns) - 1}"), None)
        if edge is None:
            self.skipTest("outer Description separator is outside the viewport")
        tree.event_generate("<ButtonPress-1>", x=edge, y=10)
        tree.event_generate("<B1-Motion>", x=edge - 40, y=10)
        tree.event_generate("<ButtonRelease-1>", x=edge - 40, y=10)
        self.assertEqual(tree.column("desc", "width"), width)

    def test_legacy_column_preferences_load_then_save_as_normal_widths(self):
        self.app.config["pinned_name_width"] = 235
        self.app.config["pinned_desc_width"] = 175
        self.app.config["column_widths"] = {}
        self.app._apply_columns()
        self.assertEqual(self.app.tree.column("#0", "width"), self.app._px(235))
        self.assertEqual(self.app.tree.column("desc", "width"), self.app._px(175))
        self.app._save_widths()
        self.assertEqual(self.app.config["column_widths"]["name"], 235)
        self.assertEqual(self.app.config["column_widths"]["desc"], 175)

    def test_sidebar_queue_label_is_compact_and_stateful(self):
        engine = self.app.engine
        engine.queues["Nightly"] = 1
        engine.get_queue = lambda name: {
            "name": name, "running": name != "Nightly", "schedule": {}
        }
        engine.queue_tasks = lambda name: [object()] if name == "Nightly" else []
        self.app._rebuild_queue_nodes(select=False)
        self.assertEqual(self.app.cat_tree.item("queue:Default", "text"),
                         "Main (0) · Running")
        self.assertEqual(self.app.cat_tree.item("queue:Nightly", "text"),
                         "Nightly (1) · Stopped")
        self.assertIn("queue_stopped",
                      self.app.cat_tree.item("queue:Nightly", "tags"))

    def test_toolbar_queue_buttons_have_independent_pickers(self):
        cells = [cell for cell in self.app._toolbar_cells
                 if hasattr(cell, "queue_picker")]
        self.assertEqual(len(cells), 2)
        self.assertTrue(all(cell.queue_picker.winfo_exists() for cell in cells))
        self.assertTrue(all(isinstance(cell.queue_picker, tk.Button) for cell in cells))
        self.assertTrue(all(int(cell.queue_picker.place_info()["height"]) ==
                            int(cell.cget("height")) for cell in cells))
        widths = [int(cell.queue_picker.place_info()["width"]) for cell in cells]
        self.app._toolbar_size(0.85)
        self.assertTrue(all(int(cell.queue_picker.place_info()["height"]) ==
                            int(cell.cget("height")) for cell in cells))
        self.assertEqual(widths, [int(cell.queue_picker.place_info()["width"])
                                  for cell in cells])
        engine = self.app.engine
        engine.queues["Nightly"] = 1
        engine.get_queue = lambda name: {"running": name == "Default"}
        menus = []
        with patch.object(tk.Menu, "tk_popup",
                          lambda menu, *_args: menus.append(menu)):
            self.app._queue_dropdown(cells[0].queue_picker, "start_queue")
        self.assertEqual(menus[0].entrycget(0, "label"), "Main")
        self.assertEqual(menus[0].entrycget(0, "state"), "disabled")
        self.assertEqual(menus[0].entrycget(1, "label"), "Nightly")
        with patch.object(self.app, "_start_queue_named") as start:
            menus[0].invoke(1)
            start.assert_called_once_with("Nightly")

    def test_toolbar_icon_and_caption_share_hover_and_action(self):
        action = MagicMock()
        self.app._tool_button(self.app.toolbar, "add", "Together",
                              "#69c977", action)
        cell = self.app._toolbar_cells[-1]
        try:
            cell.pack_configure(before=self.app._toolbar_cells[0])
            self.root.deiconify()
            self.root.update()
            cell.icon_canvas.event_generate("<Enter>")
            self.assertEqual(cell.caption.cget("bg"), main.TOOLBAR_BG)
            self.assertEqual(cell.cget("bg"), main.TOOLBAR_BG)
            cell.caption.event_generate("<Button-1>")
            action.assert_called_once()
            self.assertEqual(cell.icon_canvas.cget("bg"), main.TOOLBAR_BG)
            cell.caption.event_generate("<Leave>", x=-20, y=-20)
            self.assertEqual(cell.icon_canvas.cget("bg"), main.HEADER_BG)
            self.app._apply_toolbar_size()
            self.assertGreaterEqual(int(cell.cget("width")),
                                    tkfont.nametofont("TkDefaultFont").measure(
                                        cell.toolbar_label))
        finally:
            self.app._toolbar_cells.remove(cell)
            cell.destroy()

    def test_scheduler_daily_schedule_round_trip_and_invalid_input(self):
        import os
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "scheduler.db"))
        engine.create_queue("Nightly")
        dialog = None
        try:
            dialog = dialogs.SchedulerWindow(self.root, engine, "Nightly")
            dialog.schedule_enabled.set(True)
            dialog.mode.set("daily")
            dialog.start_time.set("23:45")
            dialog.stop_time.set("01:00")
            self.assertTrue(dialog._apply(refresh=False))
            self.assertEqual(engine.get_queue("Nightly")["schedule"]["time"], "23:45")
            dialog._queue_selected()
            self.assertEqual(dialog.start_time.get(), "23:45")
            self.assertEqual(dialog.stop_time.get(), "01:00")
            dialog.start_time.set("invalid")
            with patch.object(dialogs.messagebox, "showerror") as error:
                self.assertFalse(dialog._apply(refresh=False))
                error.assert_called_once()
        finally:
            if dialog is not None:
                dialog.destroy()
            engine.shutdown()

    def test_scheduler_close_does_not_stop_running_queue(self):
        import os
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "close.db"))
        engine.create_queue("Nightly")
        engine.start_queue("Nightly")
        dialog = None
        try:
            dialog = dialogs.SchedulerWindow(self.root, engine, "Nightly")
            dialog._close()  # nothing dirty: no Apply, no stop
            self.assertTrue(engine.get_queue("Nightly")["running"])
        finally:
            if dialog is not None:
                dialog.destroy()
            engine.shutdown()

    def test_scheduler_only_limit_enables_apply_and_close_saves_without_prompt(self):
        import os
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "auto-close.db"))
        engine.create_queue("Nightly")
        dialog = None
        try:
            dialog = dialogs.SchedulerWindow(self.root, engine, "Nightly")
            self.assertIsNone(self.button_with_text(dialog, "Rename…"))
            self.assertIsNone(self.button_with_text(dialog, "Move"))
            self.assertFalse(hasattr(dialog, "move_box"))
            self.assertEqual(dialog.move_up_button.cget("text"), "↑")
            self.assertEqual(dialog.move_down_button.cget("text"), "↓")
            self.assertEqual(dialog.remove_button.cget("text"), "✕")
            self.assertIn("disabled", dialog.apply_button.state())
            dialog.schedule_enabled.set(True)
            dialog.mode.set("daily")
            dialog.start_time.set("23:45")
            self.assertIn("disabled", dialog.apply_button.state())
            dialog.limit.set("3")
            self.assertNotIn("disabled", dialog.apply_button.state())
            dialog.limit.set("1")
            self.assertIn("disabled", dialog.apply_button.state())
            dialog.limit.set("3")
            with patch.object(dialogs.messagebox, "askyesnocancel") as prompt:
                dialog._close()
                prompt.assert_not_called()
            self.assertEqual(engine.get_queue("Nightly")["max_active"], 3)
            self.assertEqual(engine.get_queue("Nightly")["schedule"]["time"], "23:45")
        finally:
            if dialog and dialog.winfo_exists():
                dialog.destroy()
            engine.shutdown()

    def test_scheduler_start_keeps_unsaved_schedule_fields(self):
        import os
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "preserve.db"))
        engine.create_queue("Nightly")
        dialog = None
        try:
            dialog = dialogs.SchedulerWindow(self.root, engine, "Nightly")
            self.assertIn("disabled", dialog.stop_button.state())
            self.assertNotIn("disabled", dialog.start_button.state())
            self.assertFalse(hasattr(dialog, "start_picker"))
            self.assertFalse(hasattr(dialog, "stop_picker"))
            dialog.schedule_enabled.set(True)
            dialog.mode.set("daily")
            dialog.start_time.set("22:30")
            self.assertTrue(dialog._dirty)
            dialog._start()
            self.assertTrue(engine.get_queue("Nightly")["running"])
            self.assertIn("disabled", dialog.start_button.state())
            self.assertNotIn("disabled", dialog.stop_button.state())
            self.assertEqual(dialog.start_time.get(), "22:30")
            self.assertTrue(dialog._dirty)
            self.assertIn("Running", dialog.queue_tree.item(
                dialog.queue_tree.selection()[0], "text"))
            dialog._stop()
            self.assertIn("disabled", dialog.stop_button.state())
        finally:
            if dialog is not None:
                dialog.destroy()
            engine.shutdown()

    def test_light_mode_updates_and_persists_palette(self):
        view = self.app._make_menu("View")
        self.assertIn("Light mode", [view.entrycget(i, "label")
                                    for i in range(view.index("end") + 1)
                                    if view.type(i) != "separator"])
        self.app._set_theme("light")
        self.assertEqual(self.app.config["theme"], "light")
        self.assertEqual(self.root.cget("bg"), main.THEMES["light"]["BG"])
        self.assertEqual(ttk.Style().lookup("Treeview", "background"),
                         main.THEMES["light"]["ROW_BG"])
        self.assertEqual(self.app.menu_bar.cget("bg"),
                         main.THEMES["light"]["HEADER_BG"])
        self.app._set_theme("dark")
        self.assertEqual(self.root.cget("bg"), main.THEMES["dark"]["BG"])

    def test_remove_requires_confirmation_and_preserves_files_by_default(self):
        self.app._refresh_once()
        self.app.tree.selection_set(self.app._rows["old"])
        task = SimpleNamespace(id="old", status="completed", filename="old.bin",
                               final_path=f"{self.tmp.name}/old.bin", dest_dir=self.tmp.name)
        with (patch.object(self.app.engine, "get_task", return_value=task),
              patch.object(self.app.engine, "control", create=True) as control,
              patch.object(self.app, "_confirm_remove", return_value=(False, False))):
            self.app.remove()
            control.assert_not_called()
        with (patch.object(self.app.engine, "get_task", return_value=task),
              patch.object(self.app.engine, "control", create=True) as control,
              patch.object(self.app, "_confirm_remove", return_value=(True, False)),
              patch.object(main, "recycle_file") as recycle):
            self.app.remove()
            recycle.assert_not_called()
            control.assert_called_once_with("old", "remove", keep_files=True)

    def test_remove_recycles_before_removing_list_entry(self):
        import os
        self.app._refresh_once()
        self.app.tree.selection_set(self.app._rows["old"])
        path = os.path.join(self.tmp.name, "old.bin")
        with open(path, "wb") as output:
            output.write(b"data")
        task = SimpleNamespace(id="old", status="completed", filename="old.bin",
                               final_path=path, dest_dir=self.tmp.name)
        with (patch.object(self.app.engine, "get_task", return_value=task),
              patch.object(self.app.engine, "control", create=True) as control,
              patch.object(self.app, "_confirm_remove", return_value=(True, True)),
              patch.object(main, "recycle_file", side_effect=OSError("locked")) as recycle,
              patch.object(main.messagebox, "showerror") as error):
            self.app.remove()
            recycle.assert_called_once_with(path)
            control.assert_not_called()
            error.assert_called_once()
        with (patch.object(self.app.engine, "get_task", return_value=task),
              patch.object(self.app.engine, "control", create=True) as control,
              patch.object(self.app, "_confirm_remove", return_value=(True, True)),
              patch.object(main, "recycle_file") as recycle):
            self.app.remove()
            recycle.assert_called_once_with(path)
            control.assert_called_once_with("old", "remove", keep_files=False)

    def test_clear_completed_does_not_use_selected_removal_prompt(self):
        self.app.engine.tasks = [SimpleNamespace(id="old", status="completed")]
        with (patch.object(self.app, "_confirm_remove") as prompt,
              patch.object(self.app.engine, "control", create=True) as control):
            self.app.clear_completed()
            prompt.assert_not_called()
            control.assert_called_once_with("old", "remove")

    def test_remove_prompt_offers_no_yes_and_optional_recycling(self):
        def answer():
            dialog = next(child for child in self.root.winfo_children()
                          if isinstance(child, tk.Toplevel) and
                          child.title() == "Remove downloads")
            controls = dialog.winfo_children()[0].winfo_children()
            checkbox = next(child for child in controls
                            if isinstance(child, (tk.Checkbutton, ttk.Checkbutton)))
            self.assertEqual(str(checkbox.cget("bg")).lower(), str(main.BG).lower())
            checkbox.invoke()
            self.button_with_text(dialog, "Yes").invoke()

        self.root.after(10, answer)
        self.assertEqual(self.app._confirm_remove(2), (True, True))

    def test_settings_save_has_no_success_message(self):
        self.app.engine.tasks = []
        fake = SimpleNamespace(result={"download_dir": self.tmp.name,
                                        "temp_dir": self.tmp.name, "threads": 2},
                               )
        with (patch.object(dialogs, "OptionsDialog", return_value=fake),
              patch.object(self.root, "wait_window"),
              patch.object(main.messagebox, "showinfo") as info):
            self.app.settings()
            info.assert_not_called()

    def test_file_info_start_download_does_not_start_its_queue(self):
        result = {
            "action": "start", "url": "https://test/file.bin",
            "filename": "file.bin", "dest_path": self.tmp.name + "/file.bin",
            "category": "General", "queue": "Default",
        }
        task = SimpleNamespace(id="individual", queue_name="Default")
        self.app.config["progress_view"] = "none"
        with (patch.object(main, "FileInfoDialog",
                           return_value=SimpleNamespace(result=result)),
              patch.object(self.root, "wait_window"),
              patch.object(self.app, "_check_duplicate", return_value="file.bin"),
              patch.object(self.app.engine, "add", create=True, return_value=task) as add,
              patch.object(self.app.engine, "request_resume", create=True) as resume,
              patch.object(self.app.engine, "start_queue", create=True) as start_queue):
            self.app.show_file_info({"url": result["url"], "category": "Documents"})
        self.assertEqual(add.call_args.kwargs["queue_name"], "Default")
        resume.assert_called_once_with("individual")
        start_queue.assert_not_called()

    def test_properties_uses_active_light_palette(self):
        self.app._set_theme("light")
        task = SimpleNamespace(id="old", filename="old.bin",
                               final_path="", dest_dir=self.tmp.name,
                               total_size=0, status="completed", url="https://test/old",
                               description="", source_url="", headers={})
        dialog = main.FilePropertiesDialog(self.root, self.app, task)
        try:
            palette = main.THEMES["light"]
            self.assertEqual(dialog.cget("bg"), palette["BG"])
            self.assertEqual(dialog.winfo_children()[0].cget("bg"), palette["BG"])
            self.assertEqual(ttk.Style().lookup("TEntry", "fieldbackground",
                                                ("readonly",)), palette["ROW_BG"])
        finally:
            dialog.destroy()

    def test_scheduler_spinners_have_larger_controls(self):
        import os
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "spinners.db"))
        dialog = dialogs.SchedulerWindow(self.root, engine)
        try:
            spinners = [w for frame in (dialog.once_frame, dialog.stop_frame)
                        for w in frame.winfo_children() if isinstance(w, ttk.Spinbox)]
            self.assertEqual(len(spinners), 6)
            self.assertTrue(all(w.cget("style") == "Scheduler.TSpinbox" for w in spinners))
            self.assertEqual(ttk.Style().lookup("Scheduler.TSpinbox", "arrowsize"), 15)
        finally:
            dialog.destroy()
            engine.shutdown()

    def test_scheduler_drag_order_persists_and_rejects_cross_section(self):
        import os
        import time
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "drag.db"))
        engine.create_queue("Nightly")
        jobs = [engine.add(f"https://test/{name}", filename=f"{name}.bin",
                           queue_name="Nightly",
                           scheduled_start=time.time() + 3600)
                for name in ("a", "b", "c")]
        dialog = None
        try:
            dialog = dialogs.SchedulerWindow(self.root, engine, "Nightly")
            ids = [task.id for task in engine.queue_tasks("Nightly")]
            self.assertEqual(ids, [job.id for job in jobs])
            drag = {"source": (ids[2],), "target": ids[0], "side": "before",
                    "moving": True}
            result = dialog._drop_order(drag)
            self.assertIsNotNone(result)
            self.assertEqual(result[1], [ids[2], ids[0], ids[1]])
            self.assertTrue(engine.reorder_jobs("Nightly", result[1] + result[2]))
            self.assertEqual([task.id for task in engine.queue_tasks("Nightly")],
                             [ids[2], ids[0], ids[1]])
            # A pending file cannot be dropped into the error section.
            jobs[1].status = "error"
            jobs[1]._persist_job(status="error")
            dialog._load_files()
            drag = {"source": (ids[0],), "target": ids[1], "side": "before",
                    "moving": True}
            self.assertIsNone(dialog._drop_order(drag))
            dialog.files_tree.item(ids[1], tags=("odd", "drop"))
            dialog._drop_marker = ids[1]
            dialog._clear_drop_marker()
            self.assertEqual(dialog.files_tree.item(ids[1], "tags"), ("odd",))
        finally:
            if dialog is not None:
                dialog.destroy()
            engine.shutdown()

    def test_multiselect_queue_assignment_uses_all_eligible_rows(self):
        self.app.engine.queues["Nightly"] = 1
        self.app.engine.jobs.append({
            **self.app.engine.jobs[1], "id": "third", "filename": "third.bin",
            "status": "queued", "created_at": 3
        })
        self.app._refresh_once()
        selected = (self.app._rows["new"], self.app._rows["third"])
        self.app.tree.selection_set(selected)
        with patch.object(self.app.engine, "assign_jobs", create=True,
                          return_value=True) as assign:
            self.app._assign_selected("Nightly")
        assign.assert_called_once_with(["new", "third"], "Nightly")
        self.assertEqual(set(self.app.tree.selection()), set(selected))

    def test_column_widths_are_user_resizable_and_not_reset_on_layout(self):
        self.app.tree.column("#0", width=430)
        self.app.tree.column("size", width=175)
        self.app._layout_columns(SimpleNamespace(width=480))
        self.assertEqual(self.app.tree.column("#0", "width"), 430)
        self.assertEqual(self.app.tree.column("size", "width"), 175)
        self.assertEqual(self.app.tree.column("#0", "minwidth"), 160)
        self.assertEqual(self.app.tree.column("size", "minwidth"), 35)
        self.assertGreater(self.app.tree.xview()[1] - self.app.tree.xview()[0], 0)

    def test_add_url_uses_category_destination(self):
        data = {"url": "https://test/clip.mp4", "filename": "clip.mp4",
                "threads": 2, "queue_name": "Default", "speed_limit": 0}
        folder = __import__("os").path.join(self.tmp.name, "Video")

        class Dialog:
            result = data

        self.app.config["progress_view"] = "none"
        with patch.object(main, "AddUrlDialog", return_value=Dialog()), \
              patch.object(self.root, "wait_window"), \
              patch.object(self.app.engine, "destination_for", return_value=(folder, "Video"),
                           create=True) as choose, \
              patch.object(self.app.engine, "add", create=True) as add, \
              patch.object(self.app.engine, "request_resume", create=True) as resume, \
              patch.object(self.app.engine, "start_queue", create=True) as start_queue, \
              patch.object(self.app, "_check_duplicate", return_value="clip.mp4"):
            self.app.add_url()
        choose.assert_called_once_with("clip.mp4", url=data["url"])
        self.assertEqual(add.call_args.kwargs["dest_dir"], folder)
        self.assertEqual(add.call_args.kwargs["category"], "Video")
        resume.assert_called_once_with(add.return_value.id)
        start_queue.assert_not_called()

    def test_add_url_preview_and_early_start_metadata(self):
        from tests.tiny_http_server import PAYLOAD, TinyServer
        import time

        with TinyServer() as server:
            dialog = main.AddUrlDialog(self.root, self.app.config, ["Default"])
            try:
                dialog.url.insert(0, server.url)
                dialog._schedule_preview()
                deadline = time.time() + 4
                while dialog.preview_size.cget("text") == "Size: —" and time.time() < deadline:
                    self.root.update()
                    time.sleep(0.02)
                self.assertEqual(dialog.name.get(), "sample.bin")
                self.assertEqual(dialog.preview_size.cget("text"),
                                 f"Size: {main.format_size(len(PAYLOAD))}")
                dialog.name.delete(0, "end")
                dialog.name.insert(0, "my-choice.bin")
                dialog._schedule_preview()
                deadline = time.time() + 4
                while dialog.preview_size.cget("text") == "Size: —" and time.time() < deadline:
                    self.root.update()
                    time.sleep(0.02)
                self.assertEqual(dialog.name.get(), "my-choice.bin")
            finally:
                dialog.destroy()
            early = main.AddUrlDialog(self.root, self.app.config, ["Default"])
            early.url.insert(0, server.url)
            early._ok()
            self.assertIsNone(early.result["filename"])

    def test_reference_toolbar_and_description_heading(self):
        self.assertEqual(list(self.app._actions), [
            "Add URL", "Resume", "Stop", "Stop All", "Delete",
            "Delete C...", "Options", "Scheduler", "Start Qu...",
            "Stop Qu...", "Grabber", "Tell a Friend",
        ])
        self.assertEqual(self.app.tree.heading("desc")["text"], "Description")
        self.assertTrue(self.app.cat_tree.item("All Downloads", "open"))

    def test_toolbar_uses_new_line_art_and_sidebar_icons_are_transparent(self):
        toolbar = self.app.toolbar

        def canvases(widget):
            found = [w for w in widget.winfo_children() if isinstance(w, tk.Canvas)]
            for child in widget.winfo_children():
                found.extend(canvases(child))
            return found

        drawings = [c for tile in toolbar.winfo_children() for c in canvases(tile)]
        self.assertEqual(len(drawings), 12)
        for drawing in drawings:
            kinds = [drawing.type(item) for item in drawing.find_all()]
            self.assertNotIn("text", kinds)
            if main.render_toolbar_icon_png:
                self.assertEqual(kinds, ["image"])
            else:
                self.assertGreater(len(kinds), 1)
        folder = self.app._icons["folder"]
        snapped = self.app._icon_px()
        self.assertEqual((folder.width(), folder.height()), (snapped, snapped))
        self.assertTrue(folder.transparency_get(0, 0))

    @unittest.skipUnless(sys.platform == "win32", "Windows Shell associations")
    def test_download_row_uses_windows_association_icon(self):
        self.app.engine.jobs[0]["filename"] = "archive.zip"
        self.app._refresh_once()
        icon = self.app._shell_icons.get(".zip")
        self.assertIsNotNone(icon)
        self.assertEqual((icon.width(), icon.height()),
                         (self.app._icon_px(), self.app._icon_px()))
        self.assertEqual(self.app._row_icons["old"], icon)
        self.assertEqual(self.app.tree.item(self.app._rows["old"], "image"), (str(icon),))

    def test_browser_capture_dialog_is_visible_above_other_apps(self):
        with patch.object(main.FileInfoDialog, "_probe_size"):
            dialog = main.FileInfoDialog(self.root, self.app.config, {
                "url": "https://cdn.test/file.zip", "filename": "file.zip",
            })
            try:
                self.root.update()
                self.assertTrue(dialog.winfo_viewable())
                self.assertEqual(dialog.attributes("-topmost"), 1)
                self.assertGreaterEqual(dialog.winfo_rootx(), 0)
                self.assertGreaterEqual(dialog.winfo_rooty(), 0)
            finally:
                dialog.destroy()

    def test_monitor_dpi_resizes_rows_toolbar_and_shell_icons(self):
        with patch.object(main, "windows_dpi", return_value=120):
            self.app._monitor_dpi(SimpleNamespace(widget=self.root))
            self.assertEqual(self.app._px(20), 25)
            self.assertEqual(self.app._toolbar_cells[0].cget("width"), 88)
            self.assertEqual(ttk.Style().lookup("Treeview", "rowheight"), 21)
            self.assertEqual((self.app._icons["folder"].width(),
                              self.app._icons["folder"].height()), (20, 20))
            if sys.platform == "win32":
                icon = self.app._file_icon("archive.zip")
                self.assertEqual((icon.width(), icon.height()), (20, 20))
        with patch.object(main, "windows_dpi", return_value=96):
            self.app._monitor_dpi(SimpleNamespace(widget=self.root))

    def test_windows_ui_font_drives_main_window_font_and_compact_size(self):
        import tkinter.font as tkfont

        if sys.platform == "win32":
            self.assertEqual((tkfont.nametofont("TkDefaultFont").actual("family"),
                              tkfont.nametofont("TkDefaultFont").actual("size")),
                             ("Tahoma", 8))
        self.assertEqual(self.root.minsize(), (620, 330))
        self.assertEqual(self.app._toolbar_cells[0].cget("width"), 70)

    def test_toolbar_icon_png_is_supersampled_and_transparent(self):
        if not main.render_toolbar_icon_png:
            self.skipTest("Pillow not available")
        data = main.render_toolbar_icon_png("add", "#69c977", 30)
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        image = tk.PhotoImage(data=base64.b64encode(data), format="png")
        self.assertEqual((image.width(), image.height()), (30, 30))
        self.assertTrue(image.transparency_get(0, 0))
        del image

    def test_toolbar_icons_share_bounds_and_translucent_fills(self):
        if not main.render_toolbar_icon_png:
            self.skipTest("Pillow not available")
        import io
        from PIL import Image

        for _, glyph, color, _ in main.TOOLBAR_ACTIONS:
            image = Image.open(io.BytesIO(main.render_toolbar_icon_png(
                glyph, color, 48))).convert("RGBA")
            bounds = image.getchannel("A").getbbox()
            with self.subTest(icon=glyph):
                self.assertIsNotNone(bounds)
                self.assertGreaterEqual(bounds[0], 4)
                self.assertGreaterEqual(bounds[1], 4)
                self.assertLessEqual(bounds[2], 44)
                self.assertLessEqual(bounds[3], 44)
                self.assertGreater(sum(image.getchannel("A").histogram()[1:200]), 0)

    def test_canvas_fallback_draws_every_toolbar_icon(self):
        from app.toolbar_icons import draw_toolbar_icon

        canvas = tk.Canvas(self.root, width=48, height=48)
        try:
            for _, glyph, color, _ in main.TOOLBAR_ACTIONS:
                canvas.delete("all")
                draw_toolbar_icon(canvas, glyph, color)
                self.assertGreater(len(canvas.find_all()), 0, glyph)
        finally:
            canvas.destroy()

    def test_double_click_opens_properties_by_default(self):
        self.app._selected = "old"
        with patch.object(self.app, "_properties") as properties:
            self.app._on_double_click()
            properties.assert_called_once()

    def test_properties_shows_source_and_saves_description(self):
        import os

        path = os.path.join(self.tmp.name, "finished.bin")
        with open(path, "wb") as output:
            output.write(b"complete")
        source = "https://page.test/watch/1"
        saved = []
        task = SimpleNamespace(
            id="old", filename="finished.bin", final_path=path,
            dest_dir=self.tmp.name, total_size=8, status="completed",
            url="https://cdn.test/finished.bin", source_url=source,
            headers={"Referer": "https://page.test/"}, description="",
        )
        task._persist_job = lambda: saved.append(task.description)
        self.app._selected = "old"
        with patch.object(self.app.engine, "get_task", return_value=task):
            dialog = self.app._properties()
            labels = [widget for widget in dialog.winfo_children()[0].winfo_children()
                      if isinstance(widget, tk.Label)]
            link = next(widget for widget in labels if widget.cget("text") == source)
            self.assertTrue(link.bind("<Button-1>"))
            self.assertEqual(dialog.description.get(), "")
            dialog.description.insert(0, "Saved note")
            self.button_with_text(dialog, "OK").invoke()
        self.assertEqual(saved, ["Saved note"])
        self.assertEqual(task.description, "Saved note")

    def test_properties_opens_centered_over_main_window(self):
        task = SimpleNamespace(
            id="old", filename="movie.mp4", final_path="", dest_dir=self.tmp.name,
            total_size=100, status="paused", url="https://test/movie.mp4",
            source_url="", headers={}, description="",
        )
        self.root.geometry("+200+100")
        self.root.deiconify()
        self.root.update()
        dialog = main.FilePropertiesDialog(self.root, self.app, task)
        try:
            self.root.update()
            parent_center = (self.root.winfo_rootx() + self.root.winfo_width() // 2,
                             self.root.winfo_rooty() + self.root.winfo_height() // 2)
            dialog_center = (dialog.winfo_rootx() + dialog.winfo_width() // 2,
                             dialog.winfo_rooty() + dialog.winfo_height() // 2)
            self.assertAlmostEqual(parent_center[0], dialog_center[0], delta=3)
            self.assertAlmostEqual(parent_center[1], dialog_center[1], delta=3)
        finally:
            dialog.destroy()
            self.root.withdraw()

    def test_long_row_values_are_ellipsized_but_ids_stay_intact(self):
        self.app.engine.jobs[0]["filename"] = (
            "a_very_long_download_filename_that_definitely_exceeds_the_column.bin")
        self.app.engine.jobs[0]["description"] = "description " * 40
        self.app._refresh_once()
        values = self.app.tree.item(self.app._rows["old"], "values")
        self.assertEqual(values[0], "old")
        self.assertTrue(values[1].endswith("..."))
        self.assertTrue(values[-1].endswith("..."))
        name = self.app.tree.item(self.app._rows["old"], "text")
        self.assertTrue(name.endswith("..."))
        self.assertLessEqual(
            tkfont.nametofont("TkDefaultFont").measure(name),
            self.app.tree.column("#0", "width") - self.app._px(26))

    def test_check_and_radio_labels_do_not_get_selected_background(self):
        style = ttk.Style()
        for control in ("TCheckbutton", "TRadiobutton"):
            self.assertEqual(style.lookup(control, "background", ("selected",)),
                             main.BG)
            self.assertEqual(style.lookup(control, "background",
                                          ("disabled", "selected")), main.BG)
            self.assertEqual(style.lookup(control, "foreground", ("selected",)),
                             main.FG)
            self.assertEqual(style.lookup(control, "indicatorbackground",
                                          ("selected",)), main.BLUE)

    def test_toolbar_icon_is_centered_and_queue_picker_highlights_on_hover(self):
        cell = next(c for c in self.app._toolbar_cells if hasattr(c, "queue_picker"))
        main_width = cell.icon_main.winfo_width()
        canvas = cell.icon_canvas
        self.assertEqual(canvas.winfo_x(), (main_width - canvas.winfo_width()) // 2)
        picker = cell.queue_picker
        self.assertEqual(str(picker.cget("activebackground")).lower(),
                         str(main.HOVER_BG).lower())
        self.assertTrue(picker.bind("<Enter>"))
        self.assertTrue(picker.bind("<Leave>"))

    def test_options_and_grabber_center_over_main_window(self):
        self.root.geometry("875x465+200+100")
        self.root.deiconify()
        self.root.update()
        for factory in (lambda: dialogs.OptionsDialog(self.root, self.app.config),
                        lambda: dialogs.GrabberDialog(self.root, {})):
            dialog = factory()
            try:
                self.root.update()
                center = (self.root.winfo_rootx() + self.root.winfo_width() // 2,
                          self.root.winfo_rooty() + self.root.winfo_height() // 2)
                dialog_center = (dialog.winfo_rootx() + dialog.winfo_width() // 2,
                                 dialog.winfo_rooty() + dialog.winfo_height() // 2)
                self.assertAlmostEqual(center[0], dialog_center[0], delta=3)
                self.assertAlmostEqual(center[1], dialog_center[1], delta=3)
                self.assertEqual(self.root.focus_get(), dialog,
                                 f"{dialog.title()} did not receive focus")
            finally:
                dialog.destroy()
        self.root.withdraw()

    def test_options_grabber_and_scheduler_share_reference_theme(self):
        import os
        from core import DownloadEngine
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "theme.db"))
        scheduler = options = grabber = None
        try:
            scheduler = dialogs.SchedulerWindow(self.root, engine)
            options = dialogs.OptionsDialog(self.root, self.app.config)
            grabber = dialogs.GrabberDialog(self.root, self.app.config)
            self.root.update()
            expected = str(main.THEMES[self.app.theme_mode]["BG"]).lower()
            for dialog in (scheduler, options, grabber):
                self.assertEqual(str(dialog.cget("bg")).lower(), expected)
                self.assertEqual(str(ttk.Style().lookup("TButton", "background")).lower(),
                                 str(main.TOOLBAR_BG).lower())
        finally:
            for dialog in (scheduler, options, grabber):
                if dialog and dialog.winfo_exists():
                    dialog.destroy()
            engine.shutdown()

    def test_progress_dialog_shrinks_when_details_hidden(self):
        task = SimpleNamespace(id="new", status="downloading")
        with patch.object(self.app.engine, "get_task", return_value=task):
            dialog = main.DownloadProgressDialog(self.root, self.app, "new")
        try:
            self.root.update()
            dialog.toggle_details()
            self.root.update()
            width, height = (int(part) for part in dialog.geometry().split("+")[0].split("x"))
            self.assertLessEqual(width, self.app._px(540) + 2)
            self.assertLessEqual(height, self.app._px(300) + 2)
            dialog.toggle_details()
            self.root.update()
            width, height = (int(part) for part in dialog.geometry().split("+")[0].split("x"))
            self.assertGreater(width, self.app._px(540))
        finally:
            if dialog.winfo_exists():
                dialog.destroy()

    def test_scheduler_startup_checkbox_saves_on_close(self):
        import os
        engine = DownloadEngine(self.tmp.name,
                                state_path=os.path.join(self.tmp.name, "startup.db"))
        dialog = None
        try:
            engine.create_queue("Nightly")
            dialog = dialogs.SchedulerWindow(self.root, engine, "Nightly")
            dialog.start_on_startup.set(True)
            self.assertTrue(dialog._dirty)
            dialog._close()
            schedule = engine.get_queue("Nightly")["schedule"]
            self.assertTrue(schedule["start_on_startup"])
        finally:
            if dialog and dialog.winfo_exists():
                dialog.destroy()
            engine.shutdown()

    def test_setup_window_uses_monitor_dpi_and_work_area(self):
        fake = MagicMock()
        with patch.object(window, "enable_dpi_awareness"), \
             patch.object(window, "monitor_dpi", return_value=144), \
             patch.object(window, "monitor_work_area",
                          return_value=(0, 0, 1920, 1080)), \
             patch.object(window, "dark_titlebar"):
            scale = window.setup_window(fake, 650, 470, title="MyDM Setup")
        self.assertEqual(scale, 1.5)
        fake.title.assert_called_once_with("MyDM Setup")
        fake.geometry.assert_called_once_with("975x705+472+187")
        fake.focus_force.assert_called_once()

    def test_popup_placement_stays_inside_monitor_work_area(self):
        self.root.geometry("+830+620")
        self.root.deiconify()
        self.root.update()
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        ttk.Frame(dialog, width=300, height=180).pack()
        try:
            with patch.object(window, "monitor_work_area",
                              return_value=(200, 100, 1000, 720)):
                window.center_dialog(dialog, self.root)
            self.root.update()
            self.assertGreaterEqual(dialog.winfo_x(), 200)
            self.assertGreaterEqual(dialog.winfo_y(), 100)
            self.assertLessEqual(dialog.winfo_x() + dialog.winfo_width(), 1000)
            self.assertLessEqual(dialog.winfo_y() + dialog.winfo_height(), 720)
        finally:
            dialog.destroy()
            self.root.withdraw()

    def test_center_dialog_can_skip_activation(self):
        dialog = tk.Toplevel(self.root)
        dialog.withdraw()
        ttk.Frame(dialog, width=180, height=100).pack()
        dialog.deiconify()
        try:
            with patch.object(window, "monitor_work_area",
                              return_value=(0, 0, 1000, 800)), \
                 patch.object(dialog, "lift") as lift, \
                 patch.object(dialog, "focus_force") as focus:
                window.center_dialog(dialog, self.root, activate=False)
            lift.assert_not_called()
            focus.assert_not_called()
        finally:
            dialog.destroy()
            self.root.withdraw()

    def test_file_info_dialog_does_not_raise_main_window(self):
        self.root.deiconify()
        self.root.update()
        with patch.object(main, "center_dialog") as center, \
             patch.object(main, "show_capture_dialog") as capture:
            dialog = main.FileInfoDialog(
                self.root, self.app.config,
                {"url": "https://example.test/a.mp4", "filename": "a.mp4"})
            try:
                self.root.update()
                center.assert_called_once_with(dialog, self.root, activate=False)
                capture.assert_called_once()
            finally:
                dialog.destroy()
        self.root.withdraw()

    def test_fit_window_to_content_removes_empty_space(self):
        dialog = tk.Toplevel(self.root)
        frame = ttk.Frame(dialog, width=220, height=120)
        frame.pack()
        frame.pack_propagate(False)
        dialog.deiconify()
        try:
            with patch.object(window, "monitor_work_area",
                              return_value=(0, 0, 1000, 800)):
                window.fit_window_to_content(dialog, margin_x=6, margin_y=6)
            self.root.update_idletasks()
            size, x, y = dialog.geometry().split("+")
            width, height = (int(part) for part in size.split("x"))
            self.assertLessEqual(abs(width - 232), 4)
            self.assertLessEqual(abs(height - 132), 4)
            self.assertAlmostEqual(int(x), (1000 - width) // 2, delta=4)
            self.assertAlmostEqual(int(y), (800 - height) // 2, delta=4)
        finally:
            dialog.destroy()

    def test_popup_refreshes_titlebar_after_mapping_and_activation(self):
        with patch.object(dialogs, "refresh_titlebar") as refresh:
            dialog = dialogs.OptionsDialog(self.root, self.app.config)
            try:
                self.root.update()
                self.root.after(320, self.root.quit)
                self.root.mainloop()
                self.assertEqual(refresh.call_count, 2)
                for call in refresh.call_args_list:
                    self.assertIs(call.args[0], dialog)
            finally:
                dialog.destroy()

    def test_refresh_titlebar_repaints_even_when_mode_is_already_applied(self):
        if sys.platform != "win32":
            self.skipTest("Windows non-client repaint only")
        import ctypes

        self.root.deiconify()
        self.root.update()
        with (patch.object(window, "_apply_titlebar") as apply,
              patch.object(ctypes.windll.user32, "RedrawWindow") as redraw):
            window.refresh_titlebar(self.root)
        apply.assert_called_once_with(self.root, force=True)
        self.assertEqual(redraw.call_args.args[3], 0x0501)
        self.root.withdraw()

    def test_titlebar_dark_mode_matches_main_and_options(self):
        if sys.platform != "win32":
            self.skipTest("Windows DWM only")
        import ctypes

        def native_mode(widget):
            value = ctypes.c_int(-1)
            result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
                ctypes.c_void_p(int(widget.wm_frame(), 0)),
                20, ctypes.byref(value), ctypes.sizeof(value))
            if result != 0:
                self.skipTest("DWM immersive dark mode unavailable")
            return value.value

        self.root.deiconify()
        self.root.update()
        options = dialogs.OptionsDialog(self.root, self.app.config)
        try:
            self.root.update()
            self.app._set_theme("light")
            self.root.update()
            self.assertEqual(native_mode(self.root), 0)
            self.assertEqual(native_mode(options), 0)
            self.app._set_theme("dark")
            self.root.update()
            self.assertEqual(native_mode(self.root), 1)
            self.assertEqual(native_mode(options), 1)
        finally:
            options.destroy()
            self.root.withdraw()

    def test_properties_move_updates_saved_output_path(self):
        import os

        old = os.path.join(self.tmp.name, "old.bin")
        new = os.path.join(self.tmp.name, "renamed.bin")
        with open(old, "wb") as output:
            output.write(b"complete")
        saved = []
        task = SimpleNamespace(
            id="old", filename="old.bin", final_path=old, dest_dir=self.tmp.name,
            total_size=8, status="completed", url="https://cdn.test/old.bin",
            source_url="", headers={}, description="",
        )
        task._persist_job = lambda: saved.append(task.final_path)
        self.app._selected = "new"  # properties must use their own task
        with patch.object(self.app.engine, "get_task", return_value=task), \
             patch.object(main.filedialog, "asksaveasfilename", return_value=new):
            dialog = main.FilePropertiesDialog(self.root, self.app, task)
            dialog._move()
            self.assertEqual(dialog.path.get(), new)
            dialog.destroy()
        self.assertEqual(task.final_path, new)
        self.assertEqual(task.filename, "renamed.bin")
        self.assertEqual(saved, [new])
        self.assertTrue(os.path.isfile(new))

    def test_stop_all_pauses_without_canceling_parts(self):
        paused = []
        saved = []
        active = SimpleNamespace(status="downloading",
                                 pause=lambda: paused.append(True))
        queued = SimpleNamespace(status="queued",
                                 _persist_job=lambda: saved.append(True))
        self.app.engine.tasks = [active, queued]
        self.app.stop_all()
        self.assertEqual(paused, [True])
        self.assertEqual(queued.status, "paused")
        self.assertEqual(saved, [True])
