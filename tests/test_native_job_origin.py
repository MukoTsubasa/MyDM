"""Stage AP origin persistence using only isolated native-preview databases.

Set MYDM_NATIVE_TEST_EXE to a freshly built, standalone preview executable.
Neither the installed Beta nor its profile/database is opened by these tests.
"""

import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


EXE = Path(os.environ.get("MYDM_NATIVE_TEST_EXE", "missing-native-test-exe"))


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated build")
class NativeJobOriginTests(unittest.TestCase):
    def setUp(self):
        isolated = Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-origin-", dir=isolated if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        self.db = self.root / "LOCALAPPDATA" / "MyDM" / "native-preview.sqlite3"
        self.db.parent.mkdir()

    def cli(self, command, db=None):
        result = subprocess.run(
            [str(EXE), command, str(db or self.db)],
            env=self.env, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def host(self, messages):
        frames = b"".join(
            struct.pack("<I", len(body)) + body
            for body in (json.dumps(message).encode() for message in messages)
        )
        result = subprocess.run(
            [str(EXE), "--native-host"], input=frames,
            env=self.env, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        answers = []
        raw = result.stdout
        while raw:
            self.assertGreaterEqual(len(raw), 4)
            (length,) = struct.unpack("<I", raw[:4])
            answers.append(json.loads(raw[4:4 + length]))
            raw = raw[4 + length:]
        self.assertEqual(len(answers), len(messages))
        return answers

    def origins(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(
                "SELECT capture_id, origin, status FROM native_jobs ORDER BY id"
            ).fetchall()

    def test_manual_creation_and_restart(self):
        self.cli("--self-test")
        self.assertEqual(self.origins(), [
            ("", "manual", "paused"), ("", "manual", "queued"),
        ])
        self.cli("--recover")
        self.assertEqual(self.origins(), [
            ("", "manual", "paused"), ("", "manual", "queued"),
        ])
        with closing(sqlite3.connect(self.db)) as connection:
            columns = [row[1] for row in connection.execute(
                "PRAGMA table_info(native_jobs)")]
            self.assertEqual(columns.count("origin"), 1)
            connection.execute(
                "INSERT INTO native_jobs(url,filename,path,status) "
                "VALUES('http://localhost/local','local','local','paused')"
            )
            connection.commit()
        self.assertEqual(self.origins()[-1][1], "unknown")

    def test_captured_with_and_without_id_survives_restart(self):
        url = "https://example.test/origin.bin"
        answers = self.host([
            {"id": 1, "action": "enqueue", "captureId": "origin-id",
             "url": url, "filename": "origin.bin"},
            {"id": 2, "action": "enqueue", "captureId": "origin-id",
             "url": url, "filename": "origin.bin"},
            {"id": 3, "action": "fileInfo",
             "url": "https://example.test/file-info.bin",
             "filename": "file-info.bin"},
        ])
        self.assertTrue(all(answer["ok"] for answer in answers), answers)
        self.assertTrue(answers[0]["prompt_required"], answers[0])
        self.assertTrue(answers[1]["prompt_required"], answers[1])
        self.assertEqual(answers[0]["taskId"], answers[1]["taskId"])
        self.assertEqual(self.origins(), [
            ("origin-id", "captured", "awaiting"),
            ("", "captured", "awaiting"),
        ])
        self.cli("--recover")
        self.assertEqual(self.origins(), [
            ("origin-id", "captured", "awaiting"),
            ("", "captured", "awaiting"),
        ])

    def test_upgrade_only_backfills_legacy_capture_ids(self):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute(
                "CREATE TABLE native_jobs("
                "id INTEGER PRIMARY KEY, url TEXT NOT NULL, "
                "filename TEXT NOT NULL, path TEXT NOT NULL, "
                "status TEXT NOT NULL, capture_id TEXT NOT NULL DEFAULT '')"
            )
            connection.executemany(
                "INSERT INTO native_jobs(url,filename,path,status,capture_id) "
                "VALUES(?, ?, ?, 'paused', ?)",
                [(f"https://example.test/{i}", str(i), str(i), capture_id)
                 for i, capture_id in enumerate(("old-id", "", ""), 1)],
            )
            connection.commit()
        self.cli("--recover")
        self.assertEqual([row[1] for row in self.origins()],
                         ["captured", "unknown", "unknown"])
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("UPDATE native_jobs SET origin='captured' WHERE id=2")
            connection.execute("UPDATE native_jobs SET origin='manual' WHERE id=1")
            connection.commit()
        self.cli("--recover")
        self.assertEqual([row[1] for row in self.origins()],
                         ["manual", "captured", "unknown"])
        with closing(sqlite3.connect(self.db)) as connection:
            columns = [row[1] for row in connection.execute(
                "PRAGMA table_info(native_jobs)")]
            self.assertEqual(columns.count("origin"), 1)

    def test_upgrade_without_capture_id(self):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute(
                "CREATE TABLE native_jobs(id INTEGER PRIMARY KEY, "
                "url TEXT NOT NULL, filename TEXT NOT NULL, "
                "path TEXT NOT NULL, status TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO native_jobs(url,filename,path,status) "
                "VALUES('https://example.test/old','old','old','paused')"
            )
            connection.commit()
        self.cli("--recover")
        self.assertEqual(self.origins(), [("", "unknown", "paused")])

    def test_captured_private_initial_url_never_reaches_origin(self):
        class RecordedOrigin(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), RecordedOrigin)
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        # The normal executable cannot opt out of capture policy, even if
        # launched from a shell that used a private-host test fixture.
        self.env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"
        url = f"http://127.0.0.1:{server.server_port}/captured-enqueue"
        url_info = f"http://127.0.0.1:{server.server_port}/captured-fileinfo"
        answers = self.host([
            {"id": 1, "action": "enqueue", "captureId": "captured-private",
             "url": url, "filename": "captured.bin"},
            {"id": 2, "action": "fileInfo", "url": url_info,
             "filename": "file-info-private.bin"},
        ])
        self.assertTrue(all(answer["ok"] for answer in answers), answers)
        self.assertTrue(answers[0]["prompt_required"], answers[0])
        self.assertTrue(answers[1]["prompt_required"], answers[1])
        self.assertEqual([origin for _, origin, _ in self.origins()],
                         ["captured", "captured"])
        # Both captures are awaiting a user decision; simulate "later" in
        # this isolated preview DB to exercise the same worker policy after
        # restart.
        with closing(sqlite3.connect(self.db)) as connection:
            awaiting = connection.execute(
                "SELECT id FROM native_jobs WHERE status='awaiting' "
                "AND prompt_kind='file_info' ORDER BY id"
            ).fetchall()
            self.assertEqual(len(awaiting), 2, awaiting)
            connection.execute(
                "UPDATE native_jobs SET status='paused' "
                "WHERE status='awaiting' AND prompt_kind='file_info'")
            connection.commit()
        for task_id in (answers[0]["taskId"], answers[1]["taskId"]):
            attempt = subprocess.run(
                [str(EXE), "--resume", str(task_id), str(self.db)],
                env=self.env, capture_output=True, timeout=30)
            self.assertNotEqual(attempt.returncode, 0)
        self.assertEqual(server.requests, [])

    def test_browser_replacement_cannot_inherit_manual_lan_access(self):
        self.cli("--recover")
        server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        contacts = []
        def record_contact(request, address):
            contacts.append(address)
            return False
        server.verify_request = record_contact
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        target = self.root / "refreshed.bin"
        with closing(sqlite3.connect(self.db)) as conn:
            job = conn.execute(
                "INSERT INTO native_jobs(url,filename,path,status,origin) "
                "VALUES('https://example.test/old',?,?,'paused','manual')",
                (target.name, str(target))).lastrowid
            conn.commit()
        response, = self.host([{
            "id": 1, "action": "control", "command": "refresh_url", "taskId": job,
            "url": f"http://127.0.0.1:{server.server_port}/new",
        }])
        self.assertTrue(response["ok"], response)
        self.cli("--recover")
        self.assertEqual(self.origins(), [("", "captured", "paused")])
        attempt = subprocess.run([EXE, "--resume", str(job), self.db],
                                 env=self.env, timeout=30)
        self.assertEqual(attempt.returncode, 4)
        self.assertEqual(contacts, [])
        self.assertFalse(target.exists())

    def test_cli_honors_proxy_only_for_explicit_manual_jobs(self):
        class RecordingProxy(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_args):
                pass

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), RecordingProxy)
        proxy.requests = []
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        self.cli("--recover")
        url = "http://origin.invalid/file"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                         "VALUES('proxy_url',?)", (f"127.0.0.1:{proxy.server_port}",))
            conn.commit()
        manual = self.root / "manual.bin"
        subprocess.run([EXE, "--download", url, manual, self.db],
                       env=self.env, check=True, timeout=30)
        self.assertEqual(manual.read_bytes(), b"ok")
        self.assertTrue(proxy.requests)
        self.assertEqual(set(proxy.requests), {url})
        proxy.requests.clear()
        for origin in ("captured", "unknown"):
            target = self.root / f"{origin}.bin"
            with closing(sqlite3.connect(self.db)) as conn:
                job = conn.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,origin) "
                    "VALUES(?,?,?,'paused',?)",
                    (url, target.name, str(target), origin)).lastrowid
                conn.commit()
            result = subprocess.run([EXE, "--resume", str(job), self.db],
                                    env=self.env, timeout=30)
            self.assertEqual(result.returncode, 4)
            self.assertFalse(target.exists())
            self.assertEqual(proxy.requests, [])


if __name__ == "__main__":
    unittest.main()
