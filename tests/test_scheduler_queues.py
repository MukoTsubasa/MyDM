"""Queue migration, membership and schedule regression tests."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from app.config_store import ConfigStore
from core import DownloadEngine
from core.state import StateStore


class CaptureContractTests(unittest.TestCase):
    def test_normalize_strips_credentials_and_validates_manifest(self):
        from app.capture import normalize_capture
        clean = normalize_capture({
            "url": "https://cdn.test/file.mp4?sig=abc", "filename": "a.mp4",
            "captureId": "cid", "observed": True,
            "requestHeaders": {"User-Agent": "browser", "Cookie": "session=x",
                               "Authorization": "Bearer y", "Referer": "https://p.test/"},
            "cookies": "cdn=z", "manifestBody": "not a playlist",
        })
        self.assertEqual(clean["captureId"], "cid")
        self.assertTrue(clean["observed"])
        self.assertNotIn("Cookie", clean["requestHeaders"])
        self.assertNotIn("Authorization", clean["requestHeaders"])
        self.assertEqual(clean["cookies"], "cdn=z")
        self.assertEqual(clean["manifestBody"], "")
        with self.assertRaises(ValueError):
            normalize_capture({"url": "file:///C:/secret"})

    def test_capture_id_is_persisted_and_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            state = os.path.join(folder, "state.db")
            engine = DownloadEngine(folder, state_path=state)
            first = engine.add("https://test/a.bin", filename="a.bin",
                               capture_id="capture-1")
            second = engine.add("https://test/a.bin", filename="a.bin",
                                capture_id="capture-1")
            self.assertIs(first, second)
            self.assertEqual(len(engine.tasks), 1)
            engine.shutdown()
            engine = DownloadEngine(folder, state_path=state)
            self.assertEqual(engine.get_task(first.id).capture_id, "capture-1")
            engine.shutdown()


class ConfigStoreTests(unittest.TestCase):
    def test_dark_remains_default_and_light_is_opt_in(self):
        from app.config_store import validate

        with tempfile.TemporaryDirectory() as folder:
            store = ConfigStore(os.path.join(folder, "config.json"))
            self.assertEqual(store.load()["theme"], "dark")
            self.assertTrue(store.save({"theme": "light"}))
            self.assertEqual(store.load()["theme"], "light")
            self.assertEqual(validate({"theme": "unknown"})["theme"], "dark")

    def test_atomic_save_and_corrupt_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "config.json")
            store = ConfigStore(path, {"download_dir": folder})
            self.assertTrue(store.save({"threads": 4, "download_dir": folder}))
            with open(path, encoding="utf-8") as source:
                self.assertEqual(json.load(source)["threads"], 4)
            with patch("app.config_store.os.replace", side_effect=OSError("locked")):
                self.assertFalse(store.save({"threads": 7, "download_dir": folder}))
            with open(path, encoding="utf-8") as source:
                self.assertEqual(json.load(source)["threads"], 4)
            with open(path, "w", encoding="utf-8") as target:
                target.write("{broken")
            self.assertEqual(store.load()["threads"], 8)
            self.assertTrue(any(name.startswith("config.json.corrupt-")
                                for name in os.listdir(folder)))


class QueueStateTests(unittest.TestCase):
    def test_legacy_schema_migration_preserves_queue_name_and_id(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = os.path.join(folder, "state.db")
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "CREATE TABLE downloads (id TEXT PRIMARY KEY, url TEXT NOT NULL,"
                    " filename TEXT NOT NULL, dest_dir TEXT NOT NULL,"
                    " temp_path TEXT NOT NULL, queue_name TEXT DEFAULT 'Default',"
                    " status TEXT NOT NULL, created_at REAL NOT NULL,"
                    " updated_at REAL NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE segments (id INTEGER PRIMARY KEY, "
                    "download_id TEXT, status TEXT, start_byte INTEGER, "
                    "end_byte INTEGER, current_byte INTEGER)"
                )
                connection.execute(
                    "INSERT INTO downloads "
                    "(id,url,filename,dest_dir,temp_path,queue_name,status,created_at,updated_at)"
                    " VALUES ('legacy','https://test/old','old.bin',?,?,'Nightly','paused',1,1)",
                    (folder, os.path.join(folder, "old.part"))
                )
            store = StateStore(path)
            queue = store.get_queue("Nightly")
            self.assertEqual(store.get_job("legacy")["queue_id"], queue["id"])
            store.close()
            store = StateStore(path)
            self.assertEqual(store.get_queue("Nightly")["id"], queue["id"])
            self.assertEqual(store.get_job("legacy")["queue_id"], queue["id"])
            store.close()

    def test_queue_delete_never_deletes_download_or_part(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state.db")
            chunk = os.path.join(folder, "real.json")
            with open(chunk, "w", encoding="utf-8") as output:
                output.write('{"keep": true}')
            store = StateStore(path)
            queue = store.create_queue("Nightly")
            store.create_job({
                "id": "item", "url": "https://test/item", "filename": "item.bin",
                "dest_dir": folder, "temp_path": chunk, "queue_name": "Nightly",
                "queue_id": queue["id"], "status": "paused",
            })
            self.assertTrue(store.delete_queue("Nightly", move_to=None))
            self.assertIsNone(store.get_queue("Nightly"))
            self.assertIsNone(store.get_job("item")["queue_id"])
            self.assertTrue(os.path.exists(chunk))
            store.close()

    def test_fresh_queues_are_stopped(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(os.path.join(folder, "state.db"))
            main = store.get_queue("Default")
            self.assertIsNotNone(main)
            self.assertFalse(main["running"])
            custom = store.create_queue("Later")
            self.assertFalse(custom["running"])
            explicit = store.create_queue("Now", running=True)
            self.assertTrue(explicit["running"])
            store.close()

    def test_finish_sink_and_validated_reorder(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(os.path.join(folder, "state.db"))
            queue = store.create_queue("Nightly")
            qid = queue["id"]
            with open(os.path.join(folder, "a.part"), "wb") as target:
                target.write(b"chunk")
            for job_id, status in (("a", "queued"), ("b", "queued"),
                                   ("c", "error")):
                store.create_job({
                    "id": job_id, "url": f"https://test/{job_id}",
                    "filename": f"{job_id}.bin", "dest_dir": folder,
                    "temp_path": os.path.join(folder, f"{job_id}.part"),
                    "queue_name": "Nightly", "queue_id": qid,
                    "queue_position": {"a": 0, "b": 1, "c": 2}[job_id],
                    "status": status,
                })
            self.assertTrue(store.sink_failed_job("c", qid))
            self.assertEqual([r["id"] for r in store.list_queue_jobs("Nightly")],
                             ["a", "b", "c"])
            self.assertTrue(store.finish_queued_job("a", qid))
            done = store.get_job("a")
            self.assertEqual(done["status"], "completed")
            self.assertIsNone(done["queue_id"])
            self.assertEqual(done["queue_name"], "")
            self.assertTrue(os.path.exists(os.path.join(folder, "a.part")))
            # Errors must stay below pending members.
            self.assertTrue(store.reorder_jobs("Nightly", ["b", "c"]))
            self.assertFalse(store.reorder_jobs("Nightly", ["c", "b"]))
            self.assertEqual([r["queue_position"]
                              for r in store.list_queue_jobs("Nightly")], [0, 1])
            store.close()

    def test_reorder_rejects_unknown_duplicate_foreign_and_active(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(os.path.join(folder, "state.db"))
            queue = store.create_queue("One")
            other = store.create_queue("Two")
            for job_id, status, queue_id, name in (
                    ("a", "queued", queue["id"], "One"),
                    ("b", "queued", queue["id"], "One"),
                    ("c", "queued", other["id"], "Two"),
                    ("d", "downloading", queue["id"], "One")):
                store.create_job({
                    "id": job_id, "url": f"https://test/{job_id}",
                    "filename": f"{job_id}.bin", "dest_dir": folder,
                    "temp_path": os.path.join(folder, f"{job_id}.part"),
                    "queue_name": name, "queue_id": queue_id,
                    "status": status,
                })
            self.assertFalse(store.reorder_jobs("One", ["a"]))          # incomplete
            self.assertFalse(store.reorder_jobs("One", ["a", "a", "b"]))  # duplicate
            self.assertFalse(store.reorder_jobs("One", ["a", "x"]))     # unknown
            self.assertFalse(store.reorder_jobs("One", ["a", "c"]))     # foreign
            self.assertFalse(store.reorder_jobs("One", ["a", "b", "d"]))  # active
            self.assertTrue(store.reorder_jobs("One", ["a", "b"]))
            store.close()

    def test_completed_membership_detached_on_upgrade(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state.db")
            output = os.path.join(folder, "done.bin")
            with open(output, "wb") as target:
                target.write(b"keep")
            store = StateStore(path)
            queue = store.create_queue("Nightly")
            store.create_job({
                "id": "done", "url": "https://test/done", "filename": "done.bin",
                "dest_dir": folder, "temp_path": output, "queue_name": "Nightly",
                "queue_id": queue["id"], "status": "completed",
            })
            store.close()
            store = StateStore(path)  # migration runs again, idempotently
            job = store.get_job("done")
            self.assertEqual(job["status"], "completed")
            self.assertIsNone(job["queue_id"])
            self.assertEqual(store.detach_completed_jobs(), 0)
            self.assertTrue(os.path.isfile(output))
            store.close()


class QueueEngineTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.folder.name, "state.db")
        self.engine = DownloadEngine(self.folder.name, max_concurrent=2,
                                     state_path=self.state)

    def tearDown(self):
        self.engine.shutdown()
        self.folder.cleanup()

    def test_assignment_and_reorder_survive_restart(self):
        engine = self.engine
        first = engine.add("https://test/one", filename="one.bin",
                           scheduled_start=time.time() + 3600)
        second = engine.add("https://test/two", filename="two.bin",
                            scheduled_start=time.time() + 3600)
        queue = engine.create_queue("Nightly", 1)
        self.assertTrue(engine.assign_jobs([first.id, second.id], "Nightly"))
        self.assertTrue(engine.reorder_jobs("Nightly", [second.id, first.id]))
        self.assertEqual([task.id for task in engine.queue_tasks("Nightly")],
                         [second.id, first.id])
        engine.shutdown()
        self.engine = DownloadEngine(self.folder.name, max_concurrent=2,
                                     state_path=self.state)
        self.assertEqual(self.engine.get_queue("Nightly")["id"], queue["id"])
        self.assertEqual([task.id for task in self.engine.queue_tasks("Nightly")],
                         [second.id, first.id])
        self.assertTrue(self.engine.delete_queue("Nightly", move_to=None))
        self.engine.shutdown()
        self.engine = DownloadEngine(self.folder.name, max_concurrent=2,
                                     state_path=self.state)
        self.assertEqual(self.engine.get_task(first.id).queue_name, "")
        self.assertIsNone(self.engine.get_task(first.id).queue_id)

    def test_default_is_eight_threads_and_changing_it_updates_all_jobs(self):
        engine = self.engine
        self.assertEqual(engine.threads, 8)
        first = engine.add("https://test/one", filename="one.bin")
        second = engine.add("https://test/two", filename="two.bin")
        self.assertEqual(first.thread_count, 8)
        self.assertEqual(second.thread_count, 8)
        first.thread_count, second.thread_count = 2, 3
        first._persist_job()
        second._persist_job()

        self.assertEqual(engine.set_threads(12), 12)
        self.assertEqual(engine.threads, 12)
        for task in (first, second):
            self.assertEqual(task.thread_count, 12)
            self.assertEqual(engine.get_task(task.id).thread_count, 12)
            self.assertEqual(engine.store.get_job(task.id)["max_connections"], 12)

    def test_global_and_queue_file_slots_and_manual_stop(self):
        engine = self.engine
        engine._stop.set()
        engine._scheduler.join(timeout=2)
        engine.create_queue("Nightly", 1)
        jobs = [
            engine.add(f"https://test/{index}", filename=f"{index}.bin",
                       queue_name="Nightly" if index < 2 else "Default",
                       scheduled_start=time.time() + 3600)
            for index in range(4)
        ]
        # A new queue is stopped until it is explicitly started.
        self.assertFalse(engine.get_queue("Nightly")["running"])
        self.assertFalse(engine.get_queue("Default")["running"])
        self.assertTrue(engine.start_queue("Nightly"))
        self.assertTrue(engine.start_queue("Default"))
        for task in jobs:
            task.scheduled_start = None
            task.start = lambda task=task: setattr(task, "status", "downloading")
        engine._start_queued(time.time())
        self.assertEqual(sum(task.status == "downloading" for task in jobs), 2)
        self.assertEqual(sum(task.status == "downloading" for task in jobs[:2]), 1)
        self.assertTrue(engine.stop_queue("Nightly"))
        self.assertFalse(engine.get_queue("Nightly")["running"])
        self.assertTrue(engine.get_queue("Nightly")["manual_stopped"])
        self.assertEqual(jobs[1].status, "paused")

    def test_future_schedule_does_not_start_before_time(self):
        queue = self.engine.create_queue("Nightly")
        start = time.time() + 3600
        self.engine.set_queue_schedule("Nightly", {
            "enabled": True, "mode": "once", "start_at": start
        })
        self.assertFalse(self.engine.get_queue("Nightly")["running"])
        self.engine._apply_queue_schedules(time.time())
        self.assertFalse(self.engine.get_queue("Nightly")["running"])
        self.assertTrue(self.engine.get_queue("Nightly")["id"] == queue["id"])

    def test_removed_queue_is_not_recreated_from_stale_config(self):
        self.engine.shutdown()
        self.state = os.path.join(self.folder.name, "legacy-import.db")
        self.engine = DownloadEngine(
            self.folder.name, state_path=self.state, max_concurrent=2,
            queue_limits={"Default": 2, "OldConfigQueue": 1})
        self.assertIn("OldConfigQueue", self.engine.queues)
        self.assertTrue(self.engine.delete_queue("OldConfigQueue"))
        self.engine.shutdown()
        self.engine = DownloadEngine(
            self.folder.name, state_path=self.state, max_concurrent=2,
            queue_limits={"Default": 2, "OldConfigQueue": 1})
        self.assertNotIn("OldConfigQueue", self.engine.queues)

    def test_one_time_queue_completion_keeps_row_and_output(self):
        engine = self.engine
        engine._stop.set()
        engine._scheduler.join(timeout=2)
        engine.create_queue("Once", 1)
        task = engine.add("https://test/finished.bin", filename="finished.bin",
                          queue_name="Once", scheduled_start=time.time() + 3600)
        output = os.path.join(self.folder.name, "finished.bin")
        with open(output, "wb") as target:
            target.write(b"keep")
        task.final_path = output
        task.status = "completed"
        task._persist_job()
        engine.set_queue_schedule("Once", {
            "enabled": True, "mode": "once", "start_at": time.time() - 10
        })
        engine._retire_completed_from_one_time_queues()
        self.assertEqual(task.queue_name, "")
        self.assertEqual(engine.store.get_job(task.id)["status"], "completed")
        self.assertTrue(os.path.isfile(output))

    def test_manual_stop_survives_restart_inside_schedule_window(self):
        engine = self.engine
        engine.create_queue("Nightly")
        engine.set_queue_schedule("Nightly", {
            "enabled": True, "mode": "once",
            "start_at": time.time() - 60, "stop_at": time.time() + 3600
        })
        self.assertTrue(engine.stop_queue("Nightly"))
        engine.shutdown()
        self.engine = DownloadEngine(self.folder.name, state_path=self.state)
        self.engine._reconcile_schedules_on_start(time.time())
        self.engine._apply_queue_schedules(time.time())
        self.assertFalse(self.engine.get_queue("Nightly")["running"])
        self.assertTrue(self.engine.get_queue("Nightly")["manual_stopped"])

    def test_completion_detaches_from_every_queue_type(self):
        engine = self.engine
        engine.create_queue("Once")
        engine.create_queue("Daily")
        engine.set_queue_schedule("Daily", {"enabled": True, "mode": "daily",
                                            "time": "01:00"})
        tasks = [engine.add(f"https://test/{name}", filename=f"{name}.bin",
                            queue_name=name)
                 for name in ("Once", "Daily")]
        for task in tasks:
            task.status = "completed"
            task._transition("completed")
            task._persist_job(status="completed")
        for name in ("Once", "Daily"):
            self.assertEqual(engine.queue_tasks(name), [])
            self.assertIsNone(engine.store.get_job(tasks[0].id)["queue_id"])
        self.assertEqual(engine.store.get_job(tasks[0].id)["status"], "completed")
        self.assertEqual(engine.store.get_job(tasks[1].id)["status"], "completed")

    def test_error_sinks_to_bottom_and_retry_moves_up(self):
        engine = self.engine
        engine.create_queue("Nightly", 2)
        jobs = [engine.add(f"https://test/{name}", filename=f"{name}.bin",
                           queue_name="Nightly") for name in ("a", "b", "c", "d")]
        for failed in (jobs[3], jobs[1]):  # sink d first, then b at the bottom
            failed.status = "error"
            failed.error = "boom"
            failed.error_code = "UNKNOWN"
            failed._transition("error")
            failed._persist_job(status="error")
        self.assertEqual([t.id for t in engine.queue_tasks("Nightly")],
                         [jobs[0].id, jobs[2].id, jobs[3].id, jobs[1].id])
        retry = jobs[1]
        self.assertTrue(engine.request_resume(retry.id))
        self.assertEqual(retry.status, "queued")
        # The retried file rejoins the pending section above the still-error row.
        self.assertEqual([t.id for t in engine.queue_tasks("Nightly")],
                         [jobs[0].id, jobs[2].id, jobs[1].id, jobs[3].id])
        self.assertEqual(engine.store.get_job(retry.id)["error_code"], "")

    def test_manual_resume_respects_stopped_queue_and_limits(self):
        engine = self.engine
        engine._stop.set()
        engine._scheduler.join(timeout=2)
        engine.create_queue("Nightly", 1)
        jobs = [engine.add(f"https://test/{index}", filename=f"{index}.bin",
                           queue_name="Nightly") for index in range(2)]
        for task in jobs:
            task.start = lambda task=task: setattr(task, "status", "downloading")
        engine.request_resume(jobs[0].id)
        engine._start_queued(time.time())
        self.assertEqual(jobs[0].status, "downloading")
        self.assertEqual(jobs[1].status, "queued")
        self.assertFalse(engine.get_queue("Nightly")["running"])
        engine.request_resume(jobs[1].id)
        engine._start_queued(time.time())
        self.assertEqual(jobs[1].status, "queued")  # limit of one file still holds

    def test_starting_one_new_default_download_keeps_main_queue_stopped(self):
        engine = self.engine
        engine._stop.set()
        engine._scheduler.join(timeout=2)
        first = engine.add("https://test/first", filename="first.bin")
        other = engine.add("https://test/other", filename="other.bin")
        first.start = lambda: setattr(first, "status", "downloading")

        self.assertFalse(engine.get_queue("Default")["running"])
        self.assertTrue(engine.request_resume(first.id))
        engine._start_queued(time.time())

        self.assertEqual(first.status, "downloading")
        self.assertEqual(other.status, "queued")
        self.assertFalse(engine.get_queue("Default")["running"])
        self.assertEqual(engine.get_queue("Default")["manual_stopped"], False)
        self.assertEqual(engine.store.get_job(first.id)["queue_name"], "Default")
        self.assertEqual(engine.store.get_job(other.id)["queue_name"], "Default")

    def test_start_requested_starts_only_selected_file_without_scheduler_tick(self):
        engine = self.engine
        engine._stop.set()
        engine._scheduler.join(timeout=2)
        first = engine.add("https://test/first", filename="first.bin")
        other = engine.add("https://test/other", filename="other.bin")
        first.start = lambda: setattr(first, "status", "downloading")
        self.assertTrue(engine.request_resume(first.id))
        self.assertTrue(engine.start_requested(first.id))
        self.assertEqual(first.status, "downloading")
        self.assertEqual(other.status, "queued")
        self.assertFalse(engine.get_queue("Default")["running"])

    def test_set_schedule_does_not_stop_running_queue(self):
        engine = self.engine
        engine.create_queue("Nightly")
        self.assertTrue(engine.start_queue("Nightly"))
        engine.set_queue_schedule("Nightly", {
            "enabled": True, "mode": "once", "start_at": time.time() + 3600})
        self.assertTrue(engine.get_queue("Nightly")["running"])
