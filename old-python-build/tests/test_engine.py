"""Run with: python -m unittest discover -s tests -v"""

import os
import shutil
import tempfile
import time
import unittest

from core import DownloadEngine
from core.utils import filename_from_content_disposition
from tiny_http_server import PAYLOAD, TinyServer


def started_engine(*args, **kwargs):
    """A download engine with its Main queue explicitly started.

    New queues are stopped by default; these transport tests exercise the
    download path, so they start Main as a user would from the Scheduler.
    """
    engine = DownloadEngine(*args, **kwargs)
    main = engine.get_queue("Default")
    if main and not main.get("running", False):
        engine.start_queue("Default")
    return engine


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mydm-test-")
        self.state = os.path.join(self.tmp, "state.sqlite3")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wait(self, task, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if task.status in ("completed", "error", "canceled"):
                return
            time.sleep(0.05)
        self.fail("download timed out")

    def test_segmented_download(self):
        with TinyServer() as server:
            engine = started_engine(self.tmp, threads=4, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url)
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            self.assertTrue(task.support_range)
            self.assertEqual(len(task.segments), 1)  # small files avoid extra connections
            path = os.path.join(self.tmp, "sample.bin")
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
            engine.shutdown()

    def test_start_before_preview_resolves_name_and_size_before_transfer(self):
        with TinyServer() as server:
            engine = DownloadEngine(self.tmp, state_path=self.state)
            try:
                task = engine.add(server.url)
                self.assertTrue(engine.request_resume(task.id))
                self.assertTrue(engine.start_requested(task.id))
                self._wait(task)
                self.assertEqual(task.status, "completed", task.error)
                self.assertEqual(task.filename, "sample.bin")
                self.assertEqual(task.total_size, len(PAYLOAD))
            finally:
                engine.shutdown()

    def test_completed_download_stays_completed_after_restart(self):
        with TinyServer() as server:
            engine = started_engine(self.tmp, threads=2, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url, filename="finished.bin",
                              description="Saved note")
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            finished_path = task.final_path
            task_id = task.id
            engine.shutdown()

            restored_engine = started_engine(self.tmp, threads=2, max_concurrent=1,
                                             state_path=self.state)
            restored = restored_engine.get_task(task_id)
            self.assertEqual(restored.status, "completed")
            self.assertEqual(restored.to_dict()["progress"], 1.0)
            self.assertEqual(restored.to_dict()["downloaded"], len(PAYLOAD))
            self.assertEqual(restored.final_path, finished_path)
            self.assertEqual(restored.description, "Saved note")
            self.assertTrue(os.path.isfile(restored.final_path))
            restored_engine.shutdown()

    def test_future_schedule_survives_restart_without_starting_early(self):
        start = time.time() + 3600
        end = start + 600
        engine = started_engine(self.tmp, state_path=self.state,
                                temp_dir=os.path.join(self.tmp, "chunks"))
        task = engine.add("https://example.test/future.bin", filename="future.bin",
                          queue_name="Nightly", scheduled_start=start, scheduled_end=end)
        task_id = task.id
        engine.shutdown()
        restored_engine = started_engine(self.tmp, state_path=self.state,
                                         temp_dir=os.path.join(self.tmp, "chunks"))
        try:
            restored = restored_engine.get_task(task_id)
            self.assertEqual(restored.status, "queued")
            self.assertEqual(restored.queue_name, "Nightly")
            self.assertEqual(restored.scheduled_start, start)
            self.assertEqual(restored.scheduled_end, end)
            time.sleep(0.6)
            self.assertEqual(restored.status, "queued")
        finally:
            restored_engine.shutdown()

    def test_remove_list_entry_preserves_partial_files_when_requested(self):
        engine = DownloadEngine(self.tmp, state_path=self.state)
        task = engine.add("https://example.test/partial.bin", filename="partial.bin",
                          scheduled_start=time.time() + 3600)
        part = os.path.join(self.tmp, "partial.bin.part")
        chunks = os.path.join(self.tmp, "partial-chunks")
        os.makedirs(chunks)
        with open(part, "wb") as output:
            output.write(b"partial")
        with open(os.path.join(chunks, "0"), "wb") as output:
            output.write(b"chunk")
        task._part_path = part
        task._seg_dir = chunks
        task._persist_job()
        removed_id = task.id
        self.assertTrue(engine.control(removed_id, "remove", keep_files=True))
        self.assertIsNone(engine.get_task(removed_id))
        self.assertTrue(os.path.isfile(part))
        self.assertTrue(os.path.isfile(os.path.join(chunks, "0")))
        task._persist_job()  # a late worker must not recreate the deleted entry
        engine.shutdown()
        restored = DownloadEngine(self.tmp, state_path=self.state)
        try:
            self.assertIsNone(restored.get_task(removed_id))
        finally:
            restored.shutdown()

    def test_custom_category_folder_controls_initial_destination(self):
        engine = started_engine(self.tmp, state_path=self.state)
        try:
            engine.category_router.rules = [
                {"name": "Video", "folder": "Clips", "extensions": "mp4"}]
            folder, category = engine.destination_for("movie.mp4")
            self.assertEqual((folder, category), (os.path.join(self.tmp, "Clips"), "Video"))
            folder, _ = engine.destination_for("movie.mp4", "Video")
            self.assertEqual(folder, os.path.join(self.tmp, "Clips"))
            engine.category_router.rules.append(
                {"name": "Custom", "folder": "Custom", "extensions": ""})
            folder, category = engine.destination_for("readme.unknown")
            self.assertEqual((folder, category), (self.tmp, "General"))
            folder, category = engine.destination_for("readme.unknown", "Custom")
            self.assertEqual((folder, category),
                             (os.path.join(self.tmp, "Custom"), "Custom"))
            engine.category_router.rules[0]["folder"] = "../outside"
            folder, _ = engine.destination_for("movie.mp4", "Video")
            self.assertEqual(folder, self.tmp)
        finally:
            engine.shutdown()

    def test_already_in_category_folder_does_not_gain_duplicate_suffix(self):
        folder = os.path.join(self.tmp, "Video")
        os.makedirs(folder)
        engine = started_engine(self.tmp, state_path=self.state)
        try:
            task = engine.add("https://example.test/movie.mp4",
                              filename="movie.mp4", dest_dir=folder)
            task.total_size = 4
            task.final_path = os.path.join(folder, "movie.mp4")
            task._part_path = task.final_path + ".part"
            task._seg_dir = os.path.join(folder, ".mydm-parts", task.id)
            os.makedirs(task._seg_dir)
            with open(task._part_path, "wb") as output:
                output.write(b"test")
            task._finalize()
            self.assertEqual(task.final_path, os.path.join(folder, "movie.mp4"))
            self.assertFalse(os.path.exists(os.path.join(folder, "movie (1).mp4")))
            self.assertFalse(os.path.exists(task.final_path + ".json"))
        finally:
            engine.shutdown()

    def test_split_segment_ids_and_chunk_progress_survive_restart(self):
        from core import Segment

        engine = started_engine(self.tmp, state_path=self.state)
        task = engine.add("https://example.test/large.bin", filename="large.bin")
        task.status = "paused"
        task.total_size = 300
        task.segments = [
            Segment(0, 0, 99, current=25),
            Segment(1, 200, 299, current=200),
            Segment(2, 100, 199, current=130),
        ]
        parts = os.path.join(self.tmp, ".mydm-parts", task.id)
        os.makedirs(parts)
        with open(os.path.join(parts, "seg_00002.part"), "wb") as fh:
            fh.write(b"x" * 40)
        task._persist_job()
        task._persist_segments()
        task_id = task.id
        engine.shutdown()

        restarted = started_engine(self.tmp, state_path=self.state)
        restored = restarted.get_task(task_id)
        self.assertEqual([s.index for s in restored.segments], [0, 1, 2])
        self.assertEqual(restored.segments[2].start, 100)
        self.assertEqual(restored.segments[2].current, 140)
        restarted.shutdown()

    def test_pause_resume(self):
        with TinyServer(delay=0.01) as server:
            engine = started_engine(self.tmp, threads=4, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url)
            deadline = time.time() + 5
            while task.downloaded == 0 and time.time() < deadline:
                time.sleep(0.01)
            task.pause()
            self.assertEqual(task.status, "paused")
            time.sleep(0.4)
            settled = task.downloaded
            time.sleep(0.4)
            self.assertEqual(task.downloaded, settled)
            task.resume()
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            engine.shutdown()

    def test_chunk_files_and_merge(self):
        with TinyServer(delay=0.01) as server:
            engine = started_engine(self.tmp, threads=3, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url, filename="chunks.bin")
            deadline = time.time() + 5
            while task.downloaded == 0 and time.time() < deadline:
                time.sleep(0.02)
            chunk_dir = os.path.join(self.tmp, ".mydm-parts", task.id)
            self.assertTrue(os.path.isdir(chunk_dir))
            self.assertGreater(len(os.listdir(chunk_dir)), 0)
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            self.assertFalse(os.path.exists(chunk_dir))
            with open(os.path.join(self.tmp, "chunks.bin"), "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
            engine.shutdown()

    def test_jobs_survive_engine_shutdown(self):
        with TinyServer(delay=0.02) as server:
            chunks = os.path.join(self.tmp, "separate chunks")
            engine = started_engine(self.tmp, threads=2, max_concurrent=1,
                                    state_path=self.state, temp_dir=chunks)
            first = engine.add(server.url, filename="persist.bin")
            deadline = time.time() + 5
            while first.downloaded == 0 and time.time() < deadline:
                time.sleep(0.02)
            expected = os.path.join(chunks, first.id)
            while engine.store.get_job(first.id)["chunk_dir"] != expected and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(engine.store.get_job(first.id)["chunk_dir"], expected,
                             f"status={first.status} error={first.error} "
                             f"seg={first._seg_dir} part={first._part_path}")
            self.assertTrue(os.path.isdir(expected))
            engine.shutdown()

            restarted = started_engine(self.tmp, threads=2, max_concurrent=1,
                                       state_path=self.state,
                                       temp_dir=os.path.join(self.tmp, "new chunks"))
            self.assertEqual(len(restarted.tasks), 1)
            restored = restarted.tasks[0]
            self.assertEqual(restored.filename, "persist.bin")
            self.assertEqual(restored.status, "paused")
            self.assertEqual(restored._seg_dir, expected)
            restored.resume()
            self._wait(restored)
            self.assertEqual(restored.status, "completed",
                             f"{restored.error}; total={restored.total_size}; "
                             f"part={os.path.getsize(restored._part_path) if os.path.isfile(restored._part_path) else '-'}; "
                             f"segments={[(s.start, s.end, s.current, s.downloaded) for s in restored.segments]}")
            with open(os.path.join(self.tmp, "persist.bin"), "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
            self.assertFalse(os.path.exists(expected))
            restarted.shutdown()

    def test_paused_download_can_move_and_rename_without_losing_chunks(self):
        with TinyServer(delay=0.02) as server:
            engine = started_engine(self.tmp, threads=2, state_path=self.state)
            try:
                task = engine.add(server.url, filename="before.bin")
                deadline = time.time() + 6
                while task.downloaded < 32768 and time.time() < deadline:
                    time.sleep(0.02)
                task.pause()
                time.sleep(0.2)
                previous = task.downloaded
                chunks = task._seg_dir
                new_path = os.path.join(self.tmp, "new folder", "after.bin")
                task.move_to(new_path)
                self.assertEqual(task._seg_dir, chunks)
                self.assertEqual(task.downloaded, previous)
                self.assertEqual(engine.store.get_job(task.id)["final_path"], new_path)
                with self.assertRaises(FileExistsError):
                    task.move_to(task._segment_path(task.segments[0]))
                task.resume()
                self._wait(task)
                self.assertEqual(task.status, "completed", task.error)
                with open(new_path, "rb") as result:
                    self.assertEqual(result.read(), PAYLOAD)
                completed_path = os.path.join(self.tmp, "completed.bin")
                task.move_to(completed_path)
                self.assertFalse(os.path.exists(new_path))
                self.assertTrue(os.path.isfile(completed_path))
            finally:
                engine.shutdown()

    def test_errored_download_move_persists_for_next_resume(self):
        from core import Segment

        engine = DownloadEngine(self.tmp, state_path=self.state)
        try:
            task = engine.add("https://example.test/file.bin", filename="file.bin")
            task.status = "error"
            task.final_path = os.path.join(self.tmp, "file.bin")
            task._part_path = task.final_path + ".part"
            task._seg_dir = os.path.join(self.tmp, "saved-chunks")
            os.makedirs(task._seg_dir)
            task.segments = [Segment(0, 0, 999, current=100)]
            with open(task._segment_path(task.segments[0]), "wb") as chunk:
                chunk.write(b"x" * 100)
            task._persist_job()
            task._persist_segments()
            target = os.path.join(self.tmp, "other folder", "new.bin")
            task.move_to(target)
            task_id = task.id
        finally:
            engine.shutdown()
        restarted = DownloadEngine(self.tmp, state_path=self.state)
        try:
            restored = restarted.get_task(task_id)
            self.assertEqual(restored.status, "error")
            self.assertEqual(restored.final_path, target)
            self.assertEqual(restored.filename, "new.bin")
            self.assertEqual(restored.segments[0].current, 100)
            self.assertTrue(os.path.isfile(restored._segment_path(restored.segments[0])))
        finally:
            restarted.shutdown()

    def test_explorer_move_updates_completed_job_without_second_move(self):
        from app.windows_drag import FileLocation, relocated_path

        engine = DownloadEngine(self.tmp, state_path=self.state)
        try:
            task = engine.add("https://example.test/move.bin", filename="move.bin")
            source = os.path.join(self.tmp, "move.bin")
            task.final_path = source
            with open(source, "wb") as output:
                output.write(b"complete")
            task.status = "completed"
            task._persist_job(status="completed")
            target = os.path.join(self.tmp, "destination", "renamed.bin")
            os.makedirs(os.path.dirname(target))
            location = FileLocation(source)
            try:
                os.replace(source, target)
                actual = relocated_path(source, location.current_path())
                self.assertEqual(actual, target if os.name == "nt" else None)
                if actual:
                    task.adopt_moved_file(source, actual)
                    self.assertEqual(engine.store.get_job(task.id)["final_path"], target)
                    self.assertEqual(task.filename, "renamed.bin")
                    self.assertEqual(task.dest_dir, os.path.dirname(target))
                    with open(target, "rb") as output:
                        self.assertEqual(output.read(), b"complete")
            finally:
                location.close()
            self.assertIsNone(relocated_path(source, None))
            if os.name == "nt":
                with self.assertRaises(ValueError):
                    task.adopt_moved_file(source, target)
        finally:
            engine.shutdown()

    def test_resume_after_thread_change_uses_new_connections_and_keeps_bytes(self):
        with TinyServer(delay=0.02) as server:
            engine = started_engine(self.tmp, threads=1, max_concurrent=1,
                                    state_path=self.state)
            try:
                task = engine.add(server.url, filename="resized.bin")
                deadline = time.time() + 8
                while (task.downloaded < 32768 or not task._workers) and time.time() < deadline:
                    time.sleep(0.01)
                self.assertGreater(task.downloaded, 0)
                task.pause()
                time.sleep(0.2)
                previous = task.downloaded
                engine.set_threads(4)
                task.resume()
                deadline = time.time() + 5
                while len(task.segments) < 4 and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(len(task._workers), 4)
                self.assertEqual(len(task.segments), 4)
                self.assertGreaterEqual(task.downloaded, previous)
                self._wait(task)
                self.assertEqual(task.status, "completed", task.error)
                with open(task.final_path, "rb") as result:
                    self.assertEqual(result.read(), PAYLOAD)
            finally:
                engine.shutdown()

    def test_recovered_chunks_repartition_without_losing_downloaded_prefix(self):
        from core import Segment

        with TinyServer() as server:
            engine = started_engine(self.tmp, threads=2, state_path=self.state)
            task = engine.add(server.url, filename="recovered.bin",
                              scheduled_start=time.time() + 3600)
            task.total_size = len(PAYLOAD)
            task.support_range = True
            task.final_path = os.path.join(self.tmp, "recovered.bin")
            task._part_path = task.final_path + ".part"
            task._seg_dir = os.path.join(self.tmp, ".mydm-parts", task.id)
            os.makedirs(task._seg_dir, exist_ok=True)
            first = Segment(0, 0, len(PAYLOAD) // 2 - 1, current=4096)
            second = Segment(1, len(PAYLOAD) // 2, len(PAYLOAD) - 1)
            task.segments = [first, second]
            with open(task._segment_path(first), "wb") as chunk:
                chunk.write(PAYLOAD[:4096])
            task._persist_job()
            task._persist_segments()
            engine.set_threads(4)
            try:
                task.prepare()
                self.assertEqual(len(task.segments), 4)
                self.assertEqual(task.segments[0].current, 4096)
                self.assertEqual(task.downloaded, 4096)
                with open(task._segment_path(first), "rb") as chunk:
                    self.assertEqual(chunk.read(), PAYLOAD[:4096])
                spans = sorted(task.segments, key=lambda segment: segment.start)
                self.assertEqual(spans[0].start, 0)
                self.assertEqual(spans[-1].end, len(PAYLOAD) - 1)
                self.assertTrue(all(a.end + 1 == b.start
                                    for a, b in zip(spans, spans[1:])))
                task.status = "paused"
                task.resume()
                self._wait(task)
                self.assertEqual(task.status, "completed", task.error)
                with open(task.final_path, "rb") as result:
                    self.assertEqual(result.read(), PAYLOAD)
            finally:
                engine.shutdown()

    def test_new_downloads_choose_existing_category_folders(self):
        engine = started_engine(self.tmp, state_path=self.state)
        try:
            for filename, category, folder in (
                ("clip.mp4", "Video", "Video"),
                ("song.mp3", "Music", "Music"),
                ("notes.pdf", "Documents", "Documents"),
                ("archive.zip", "Compressed", "Compressed"),
                ("installer.exe", "Programs", "Programs"),
            ):
                task = engine.add("https://example.test/" + filename,
                                  filename=filename)
                self.assertEqual(task.dest_dir, os.path.join(self.tmp, folder))
                self.assertEqual(task.category, category)
            explicit = engine.add("https://example.test/clip.mp4",
                                  filename="clip.mp4", dest_dir=self.tmp)
            self.assertEqual(explicit.dest_dir, self.tmp)
        finally:
            engine.shutdown()

    def test_content_disposition_filename(self):
        self.assertEqual(
            filename_from_content_disposition('attachment; filename="my file.zip"'),
            "my file.zip",
        )
        self.assertEqual(
            filename_from_content_disposition(
                "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf"),
            "r" + chr(0xE9) + "sum" + chr(0xE9) + ".pdf",
        )

    def test_filename_pipeline(self):
        from core.utils import resolve_filename
        self.assertEqual(
            resolve_filename(content_disposition="attachment; filename*=UTF-8''%E6%97%A5%E6%9C%AC.pdf",
                             final_url="https://cdn.example.com/dl?id=7"),
            chr(0x65E5) + chr(0x672C) + ".pdf",
        )
        self.assertEqual(
            resolve_filename(final_url="https://cdn.example.com/", 
                             original_url="https://x.test/",
                             content_type="application/pdf"),
            "download.pdf",
        )
        self.assertEqual(
            resolve_filename(final_url="https://cdn.test/path/report", 
                             content_type="text/csv"),
            "report.csv",
        )

    def test_persistence_and_recovery(self):
        with TinyServer(delay=0.02) as server:
            engine = started_engine(self.tmp, threads=2, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url, filename="recover.bin")
            deadline = time.time() + 5
            while task.downloaded == 0 and time.time() < deadline:
                time.sleep(0.01)
            job = engine.store.get_job(task.id)
            self.assertIsNotNone(job)
            self.assertEqual(job["filename"], "recover.bin")
            deadline = time.time() + 5
            while not engine.store.list_segments(task.id) and time.time() < deadline:
                time.sleep(0.05)
            self.assertGreater(len(engine.store.list_segments(task.id)), 0)
            task.cancel()
            engine.shutdown()


if __name__ == "__main__":
    unittest.main()
