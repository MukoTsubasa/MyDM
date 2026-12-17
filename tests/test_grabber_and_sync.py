"""Regressions for grabber discovery, sync queues and queue retries."""

import os
import tempfile
import time
import unittest

from core.downloader import DownloadEngine
from core.grabber import category_for, discover_page_links
from core.state import StateStore


class GrabberTests(unittest.TestCase):
    def test_discover_page_links_separates_files_from_pages(self):
        html = '''
        <a href="/files/report.pdf">Annual report</a>
        <img src="/images/hero.png">
        <a href="https://cdn.test/movie.mp4?sig=1">Movie</a>
        <a href="/about.html">About</a>
        <a href="mailto:someone@example.com">Mail</a>
        '''
        files, pages = discover_page_links(html, "https://site.test/index.html")
        urls = {item["url"] for item in files}
        self.assertIn("https://site.test/files/report.pdf", urls)
        self.assertIn("https://site.test/images/hero.png", urls)
        self.assertIn("https://cdn.test/movie.mp4?sig=1", urls)
        self.assertNotIn("mailto:someone@example.com", urls)
        self.assertIn("https://site.test/about.html", pages)
        title = next(item for item in files if item["url"].endswith("report.pdf"))
        self.assertEqual(title["title"], "Annual report")
        self.assertEqual(category_for("https://site.test/report.pdf"), "Documents")
        self.assertEqual(category_for("https://site.test/song.mp3"), "Music")

    def test_projects_persist_and_delete_without_touching_downloads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state.db")
            store = StateStore(path)
            files = [{"url": "https://site.test/a.zip", "selected": True,
                      "category": "Compressed"}]
            store.save_grabber_project("Images", {"url": "https://site.test/"},
                                       files, ["https://site.test/"])
            loaded = store.get_grabber_project("Images")
            self.assertEqual(loaded["files"], files)
            self.assertEqual(loaded["settings"]["url"], "https://site.test/")
            self.assertTrue(store.delete_grabber_project("Images"))
            self.assertIsNone(store.get_grabber_project("Images"))
            store.close()


class SyncQueueTests(unittest.TestCase):
    def test_completed_sync_member_survives_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state.db")
            store = StateStore(path)
            queue = store.create_queue("Sync", kind="sync")
            store.create_job({
                "id": "sync-job", "url": "https://site.test/file.bin",
                "filename": "file.bin", "dest_dir": folder,
                "temp_path": os.path.join(folder, "file.bin.part"),
                "queue_name": "Sync", "queue_id": queue["id"],
                "status": "queued",
            })
            self.assertTrue(store.finish_synced_job(
                "sync-job", queue["id"], time.time() + 60))
            job = store.get_job("sync-job")
            self.assertEqual(job["status"], "completed")
            self.assertEqual(job["queue_id"], queue["id"])
            store.close()

            store = StateStore(path)
            job = store.get_job("sync-job")
            self.assertEqual(job["status"], "completed")
            self.assertEqual(job["queue_id"], queue["id"])
            self.assertEqual(store.list_sync_due(time.time() + 120)[0]["id"], "sync-job")
            store.close()

    def test_normal_queue_still_detaches_completed_member(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(os.path.join(folder, "state.db"))
            queue = store.create_queue("Normal", kind="download")
            store.create_job({
                "id": "job", "url": "https://site.test/file.bin",
                "filename": "file.bin", "dest_dir": folder,
                "temp_path": os.path.join(folder, "file.bin.part"),
                "queue_name": "Normal", "queue_id": queue["id"],
                "status": "queued",
            })
            store.finish_queued_job("job", queue["id"])
            self.assertIsNone(store.get_job("job")["queue_id"])
            store.close()


class RetryTests(unittest.TestCase):
    def test_queue_retry_policy_requeues_with_backoff(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = DownloadEngine(
                folder, state_path=os.path.join(folder, "state.db"),
                max_concurrent=1)
            try:
                queue = engine.create_queue("Retries", 1)
                engine.set_queue_schedule("Retries", {"enabled": False, "max_retries": 1})
                task = engine.add("https://site.test/file.bin", filename="file.bin",
                                  queue_name="Retries",
                                  scheduled_start=time.time() + 3600)
                engine.assign_jobs([task.id], "Retries")
                engine._handle_transition(task, "error")
                self.assertEqual(task.status, "queued")
                self.assertEqual(task.retry_count, 1)
                self.assertGreater(task.scheduled_start, time.time())
                self.assertEqual(engine.get_task(task.id).status, "queued")
            finally:
                engine.shutdown()


if __name__ == "__main__":
    unittest.main()
