"""Rehearse the native migration on a disposable current Python profile."""
import hashlib
import json
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing

from core.state import StateStore


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   pathlib.Path(__file__).resolve().parents[1] / "native/out/MyDMNative.exe")


@unittest.skipUnless(os.name == "nt" and EXE.is_file(), "native preview unavailable")
class NativeMigrationLiveTests(unittest.TestCase):
    def test_current_schema_transaction_and_partial_isolation(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = pathlib.Path(temp.name)
        env = dict(os.environ, LOCALAPPDATA=temp.name, APPDATA=temp.name,
                   USERPROFILE=temp.name)
        source = root / "downloads.sqlite3"
        config = root / "config.json"
        chunks = root / "chunks"
        chunks.mkdir()
        config.write_text(json.dumps({"queues": {"Night": 2}, "theme": "light",
                                      "temp_dir": str(chunks)}), encoding="utf-8")
        native = root / "MyDM" / "native-preview.sqlite3"
        native.parent.mkdir()
        inputs = [source, config]
        strong = '"source-v1"'
        samples = [
            ("strong", 100, strong, 8),
            ("weak", 100, 'W/"weak"', 8),
            ("missing", 100, None, 8),
            ("unknown-size", None, strong, 8),
            ("short", 100, strong, 6),
            ("long", 100, strong, 12),
        ]
        with closing(StateStore(str(source))) as store:
            for i, (name, size, etag, length) in enumerate(samples):
                target = root / (name + ".bin")
                part = target.with_suffix(".bin.part")
                part.write_bytes(b"P" * length)
                other = chunks / part.name
                other.write_bytes(b"unrelated")
                inputs.extend([part, other])
                store.create_job(dict(
                    id=name, filename=target.name, dest_dir=str(root),
                    url=f"http://127.0.0.1:1/{name}", temp_path=str(part),
                    status="downloading" if i == 0 else "paused", total_size=size,
                    bytes_downloaded=8, supports_ranges=1, etag=etag,
                    capture_id="from-browser" if i == 1 else None,
                    queue_name="Night", queue_position=i, created_at=10000 + i))

        def hashes():
            return {p.name + str(p.parent): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in inputs}

        before = hashes()

        def migrate(*flags, expected=0):
            run = subprocess.run([EXE, "--migrate-python-config", config,
                                  "--python-downloads", source, *flags],
                                 env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
            self.assertEqual(hashes(), before)
            return run.stdout

        def snapshot():
            with closing(sqlite3.connect(native)) as db:
                return tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                             for table in ("native_jobs", "native_settings",
                                           "native_queues", "native_segments"))

        subprocess.run([EXE, "--recover", native], env=env, check=True, timeout=15)
        empty = snapshot()
        self.assertIn("downloads_inserted=6", migrate("--dry-run"))
        self.assertEqual(snapshot(), empty)
        # Fail in the middle of a real apply, after settings/queue writes.
        with closing(sqlite3.connect(native)) as db:
            db.execute("CREATE TRIGGER interrupt_import BEFORE INSERT ON native_jobs "
                       "WHEN NEW.python_source_id='short' BEGIN "
                       "SELECT RAISE(ABORT,'simulated failure'); END")
        self.assertIn("ok=0", migrate(expected=1))
        self.assertEqual(snapshot(), empty)
        with closing(sqlite3.connect(native)) as db:
            db.execute("DROP TRIGGER interrupt_import")
        self.assertIn("downloads_inserted=6", migrate())
        applied = snapshot()
        self.assertIn("downloads_skipped_duplicate=6", migrate())
        self.assertEqual(snapshot(), applied)
        with closing(sqlite3.connect(native)) as db:
            self.assertEqual(db.execute(
                "SELECT max_active,running FROM native_queues WHERE name='Night'"
            ).fetchone(), (2, 0))
            jobs = db.execute("SELECT python_source_id,status,size,done,origin,queue,"
                              "queue_position,validator FROM native_jobs "
                              "ORDER BY queue_position").fetchall()
            self.assertEqual(jobs, [
                (name, "paused", size or 0, 0, "captured" if i == 1 else "unknown",
                 "Night", i, strong if etag == strong else "")
                for i, (name, size, etag, _) in enumerate(samples)])
            self.assertEqual(db.execute("SELECT count(*) FROM native_segments").fetchone(), (0,))
            job = db.execute("SELECT id FROM native_jobs WHERE python_source_id='strong'"
                             ).fetchone()[0]
        # Even if the user attempts a download, native work cannot take
        # ownership of the Python file. Unknown-origin loopback is refused.
        result = subprocess.run([EXE, "--resume", str(job), native], env=env, timeout=20)
        self.assertEqual(result.returncode, 4)
        self.assertTrue((root / f"strong.bin.mydm-native-{job}.part").is_file())
        self.assertEqual(hashes(), before)
