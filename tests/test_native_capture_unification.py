"""S9: one category destination, thread default and duplicate policy.

Drives the native preview exe (MYDM_NATIVE_TEST_EXE or native/out) with
isolated APPDATA/LOCALAPPDATA/USERPROFILE and a scratch download folder.
Never touches the installed app, the live database or real downloads.
"""

import json
import os
import pathlib
import sqlite3
import struct
import subprocess
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   (ROOT / "native" / "out" / "MyDMNative.exe"))
DATA = b"unified capture body\n" * 512

if __package__:
    from .native_capture_fixture import private_host_fixture
else:
    from native_capture_fixture import private_host_fixture


def norm(path):
    return os.path.normcase(os.path.normpath(str(path)))


class BodyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(len(DATA)))
        self.end_headers()
        self.wfile.write(DATA)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "native preview not built")
class CaptureUnificationTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = os.environ.copy()
        for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            path = pathlib.Path(self.temp.name) / name
            path.mkdir()
            self.env[name] = str(path)
        self.root = pathlib.Path(self.temp.name) / "downloads"
        self.root.mkdir()
        self.db = (pathlib.Path(self.env["LOCALAPPDATA"]) / "MyDM" /
                   "native-preview.sqlite3")

    # -- helpers ---------------------------------------------------------
    def seed(self, **settings):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS native_settings("
                         "key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            for key, value in settings.items():
                if value is None:
                    conn.execute("DELETE FROM native_settings WHERE key=?",
                                 (key,))
                else:
                    conn.execute("INSERT OR REPLACE INTO native_settings"
                                 "(key,value) VALUES(?,?)", (key, value))
            conn.commit()

    def ask(self, *messages):
        raw = b"".join(
            struct.pack("<I", len(data)) + data
            for data in (json.dumps(m).encode("utf-8") for m in messages))
        proc = subprocess.run(
            (str(EXE), "--native-host"), input=raw, capture_output=True,
            timeout=60, env=self.env, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answers, out = [], proc.stdout
        while out:
            (length,) = struct.unpack("<I", out[:4])
            answers.append(json.loads(out[4:4 + length]))
            out = out[4 + length:]
        return answers

    def rows(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(
                "SELECT capture_id,filename,path,status,threads,category,"
                "prompt_kind FROM native_jobs ORDER BY id").fetchall()

    def enqueue(self, capture_id, url, filename=None, **extra):
        message = {"id": 1, "action": "enqueue", "captureId": capture_id,
                   "url": url}
        if filename is not None:
            message["filename"] = filename
        message.update(extra)
        return self.ask(message)[0]

    # -- category destination -------------------------------------------
    def test_capture_uses_the_manual_category_folder(self):
        self.seed(download_dir=str(self.root))
        self.assertTrue(self.enqueue("video-1", "https://example.test/movie.mp4",
                                     "movie.mp4")["ok"])
        self.assertTrue(self.enqueue("music-1", "https://example.test/song.mp3",
                                     "song.mp3")["ok"])
        paths = [row[2] for row in self.rows()]
        self.assertEqual(paths, [str(self.root / "Video" / "movie.mp4"),
                                 str(self.root / "Music" / "song.mp3")])
        self.assertTrue((self.root / "Video").is_dir())
        self.assertTrue((self.root / "Music").is_dir())

    def test_same_name_in_different_categories_does_not_collide(self):
        self.seed(download_dir=str(self.root))
        self.enqueue("same-video", "https://example.test/a/same.bin",
                     "same.bin", category="Video")
        self.enqueue("same-music", "https://example.test/b/same.bin",
                     "same.bin", category="Music")
        names = [row[1] for row in self.rows()]
        paths = [norm(row[2]) for row in self.rows()]
        self.assertEqual(names, ["same.bin", "same.bin"])
        self.assertEqual(paths, [
            norm(self.root / "Video" / "same.bin"),
            norm(self.root / "Music" / "same.bin")])

    def test_unsafe_or_absolute_category_falls_back_to_root(self):
        categories = [
            ("Evil", "..\\escape"),
            ("Abs", "C:\\Windows"),
        ]
        self.seed(download_dir=str(self.root),
                  categories=json.dumps([{"name": name, "folder": folder}
                                         for name, folder in categories]))
        for index, (name, _folder) in enumerate(categories):
            answer = self.enqueue(
                f"unsafe-{index}", f"https://example.test/x{index}.bin",
                f"x{index}.bin", category=name)
            self.assertTrue(answer["ok"], answer)
            self.assertTrue(answer["prompt_required"], answer)
        paths = [norm(row[2]) for row in self.rows()]
        self.assertEqual(paths, [norm(self.root / "x0.bin"),
                                 norm(self.root / "x1.bin")])
        self.assertEqual([row[3] for row in self.rows()],
                         ["awaiting", "awaiting"])

    # -- threads ---------------------------------------------------------
    def test_threads_persist_configured_default_for_capture(self):
        self.seed(download_dir=str(self.root))
        for index, (setting, expected) in enumerate(
                (("5", 5), ("99", 32), (None, 8))):
            self.seed(threads=setting)
            answer = self.enqueue(f"threads-{index}",
                                  f"https://example.test/t{index}.bin",
                                  f"t{index}.bin")
            self.assertTrue(answer["ok"], answer)
            self.assertEqual(self.rows()[-1][4], expected, setting)

    # -- duplicates / no overwrite --------------------------------------
    def test_no_overwrite_on_disk_conflict_is_numbered(self):
        self.seed(download_dir=str(self.root))
        folder = self.root / "Video"
        folder.mkdir()
        target = folder / "movie.mp4"
        target.write_bytes(b"keep me")
        answer = self.enqueue("disk-1", "https://example.test/movie.mp4",
                              "movie.mp4")
        self.assertTrue(answer["ok"], answer)
        row = self.rows()[0]
        self.assertEqual(norm(row[2]), norm(folder / "movie (1).mp4"))
        self.assertEqual(target.read_bytes(), b"keep me")

    def test_same_capture_id_is_idempotent(self):
        self.seed(download_dir=str(self.root))
        first = self.enqueue("idem-1", "https://example.test/idem.bin",
                             "idem.bin")
        second = self.enqueue("idem-1", "https://example.test/idem.bin",
                              "idem.bin")
        for answer in (first, second):
            self.assertTrue(answer["accepted_for_display"], answer)
            self.assertTrue(answer["download_persisted"], answer)
            self.assertTrue(answer["prompt_required"], answer)
        self.assertEqual(first["taskId"], second["taskId"])
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][3], rows[0][6]), ("awaiting", "file_info"))

    def test_show_file_info_off_bypasses_prompt_into_queued_job(self):
        self.seed(download_dir=str(self.root), show_file_info="0")
        answer = self.enqueue("bypass-1", "https://example.test/bypass.bin",
                              "bypass.bin")
        self.assertTrue(answer["ok"], answer)
        self.assertFalse(answer["accepted_for_display"], answer)
        self.assertTrue(answer["download_persisted"], answer)
        self.assertNotIn("prompt_required", answer)
        self.assertTrue(answer["taskId"])
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "bypass-1")
        self.assertEqual(rows[0][3], "queued")
        self.assertEqual(rows[0][6], "")

    def test_self_test_and_s9_unify_hook(self):
        # The normal self-test stays green, and the S9 hook asserts the shared
        # classifier's same-name/same-dir/same-url decisions, the category
        # containment fallbacks, thread-default resolution and no overwrite.
        db = pathlib.Path(self.temp.name) / "self.sqlite3"
        result = subprocess.run((str(EXE), "--self-test", str(db)),
                                capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        hook_db = pathlib.Path(self.temp.name) / "s9.sqlite3"
        sentinel = pathlib.Path(self.temp.name) / "s9"
        sentinel.mkdir()
        result = subprocess.run(
            (str(EXE), "--s9-unify", str(hook_db), str(sentinel)),
            capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)

    # -- capture -> loopback resume --------------------------------------
    def test_captured_file_resumes_from_loopback_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), BodyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.seed(download_dir=str(self.root))
        url = f"http://127.0.0.1:{server.server_port}/clip.mp4"
        answer = self.enqueue("loopback-1", url, "clip.mp4")
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["prompt_required"], answer)
        job, path = None, None
        with closing(sqlite3.connect(self.db)) as conn:
            job, path = conn.execute(
                "SELECT id,path FROM native_jobs").fetchone()
            conn.execute("UPDATE native_jobs SET status='paused' WHERE id=?",
                         (job,))
            conn.commit()
        env = dict(self.env)
        env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        result = subprocess.run(
            [str(private_host_fixture()), "--resume", str(job), str(self.db)],
            timeout=120, env=env, check=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(pathlib.Path(path).read_bytes(), DATA)


if __name__ == "__main__":
    unittest.main()
