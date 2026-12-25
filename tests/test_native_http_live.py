"""Adversarial single-stream responses must not finish a corrupt download."""

import os
import pathlib
import json
import sqlite3
import struct
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__:
    from .native_capture_fixture import private_host_fixture
else:
    from native_capture_fixture import private_host_fixture


EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or
                   pathlib.Path(__file__).resolve().parents[1] /
                   "native" / "out" / "MyDMNative.exe")
BODY = b"complete representation" * 512


class ResponseHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if hasattr(self.server, "requests"):
            self.server.requests.append(self.path)
        if hasattr(self.server, "peers"):
            self.server.peers.append((self.client_address[0],
                                      self.headers.get("Host")))
        if self.path == "/probe-redirect":
            self.send_response(302)
            self.send_header("Location", "/probe-sink")
            self.end_headers()
        elif self.path == "/segment-redirect":
            self.send_response(302)
            self.send_header("Location", "/segment-target")
            self.end_headers()
        elif self.path == "/segment-bad":
            self.send_response(302)
            self.send_header("Location", "file:///private-target")
            self.end_headers()
        elif self.path == "/segment-target":
            if self.headers.get("Range") == "bytes=0-0":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(BODY)}")
                self.send_header("Content-Length", "1")
                self.send_header("ETag", '"segment-v1"')
                self.end_headers()
                self.wfile.write(BODY[:1])
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.send_header("ETag", '"segment-v1"')
                self.end_headers()
                self.wfile.write(BODY)
        elif self.path in ("/probe-direct", "/probe-sink"):
            self.server.seen_probes.append(
                (self.path, self.headers.get("Referer")))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-0/{len(BODY)}")
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(BODY[:1])
        elif self.path == "/stray-partial":
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-99/{len(BODY)}")
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(BODY[:100])
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(len(BODY)))
            self.end_headers()
            self.wfile.write(BODY)

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.name == "nt" and EXE.exists(), "native preview unavailable")
class NativeHttpLiveTests(unittest.TestCase):
    def test_manual_private_initial_url_works_without_fixture_opt_in(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), ResponseHandler)
            server.requests = []
            server.peers = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            target, db = root / "blocked.bin", root / "state.sqlite3"
            url = f"http://127.0.0.1:{server.server_port}/blocked"
            env = os.environ.copy()
            env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
            # Options persists its default bypass list even with no proxy.
            # This inactive preference must not block a manual LAN request.
            subprocess.run([EXE, "--recover", db], env=env, check=True, timeout=15)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("INSERT OR REPLACE INTO native_settings(key,value) "
                             "VALUES('proxy_bypass','localhost;127.0.0.1')")
                conn.commit()
            result = subprocess.run(
                (str(EXE), "--download", url, str(target), str(db)),
                env=env, timeout=20, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("/blocked", server.requests)
            self.assertEqual(target.read_bytes(), BODY)
            self.assertTrue(server.peers)
            self.assertTrue(all(peer == "127.0.0.1" and
                                host == f"127.0.0.1:{server.server_port}"
                                for peer, host in server.peers))

    def test_segment_probe_follows_safe_redirect_manually(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), ResponseHandler)
            server.requests = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            target, db = root / "segmented.bin", root / "state.sqlite3"
            url = f"http://127.0.0.1:{server.server_port}/segment-redirect"
            result = subprocess.run(
                (str(EXE), "--download", url, str(target), str(db)),
                timeout=30, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(target.read_bytes(), BODY)
            self.assertIn("/segment-redirect", server.requests)
            self.assertIn("/segment-target", server.requests)

    def test_segment_probe_rejects_unsafe_redirect_before_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), ResponseHandler)
            server.requests = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            target, db = root / "blocked.bin", root / "state.sqlite3"
            url = f"http://127.0.0.1:{server.server_port}/segment-bad"
            result = subprocess.run(
                (str(EXE), "--download", url, str(target), str(db)),
                timeout=30, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(target.exists())
            self.assertNotIn("/private-target", server.requests)

    def test_host_probe_is_anonymous_across_validated_redirect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), ResponseHandler)
            server.seen_probes = []
            server.requests = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            env = os.environ.copy()
            for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
                folder = root / name
                folder.mkdir()
                env[name] = str(folder)
            env["MYDM_NATIVE_ALLOW_PRIVATE_HOSTS"] = "1"  # local fixture only
            base = f"http://127.0.0.1:{server.server_port}"
            message = json.dumps({
                "id": 1, "action": "probe",
                "referer": "https://private.test/signed?token=secret",
                "urls": [base + "/probe-direct", base + "/probe-redirect"],
            }).encode()
            def probe(exe):
                run = subprocess.run(
                    (str(exe), "--native-host"),
                    input=struct.pack("<I", len(message)) + message,
                    capture_output=True, env=env, timeout=20)
                self.assertEqual(run.returncode, 0, run.stderr)
                (size,) = struct.unpack("<I", run.stdout[:4])
                return json.loads(run.stdout[4:4 + size])

            # Identical input, including the inherited fixture environment.
            self.assertEqual(probe(EXE)["sizes"], {})
            self.assertEqual(server.requests, [])
            answer = probe(private_host_fixture())
            self.assertEqual(answer["sizes"][base + "/probe-direct"], len(BODY))
            # Redirects are followed manually after absolutization/DNS
            # validation, but the captured Referer is never forwarded.
            self.assertEqual(answer["sizes"][base + "/probe-redirect"], len(BODY))
            # The host probe runs independent URL probes concurrently; both
            # anonymous probes must happen, but their completion order is not
            # part of the contract.
            self.assertEqual(sorted(server.seen_probes),
                             sorted([("/probe-direct", None),
                                     ("/probe-sink", None)]))

    def test_stray_partial_never_becomes_a_completed_full_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), ResponseHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            db = root / "state.sqlite3"
            target = root / "stray.bin"
            url = f"http://127.0.0.1:{server.server_port}/stray-partial"
            result = subprocess.run((str(EXE), "--download", url, str(target), str(db)),
                                    timeout=20, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(target.exists())
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(connection.execute(
                    "SELECT status FROM native_jobs LIMIT 1").fetchone()[0], "error")

    def test_invalid_saved_validator_restarts_from_zero(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            server = ThreadingHTTPServer(("127.0.0.1", 0), ResponseHandler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            db = root / "state.sqlite3"
            target = root / "fresh.bin"
            self.assertEqual(subprocess.run(
                (str(EXE), "--recover", str(db)), timeout=15).returncode, 0)
            target.with_suffix(".bin.part").write_bytes(b"old bytes")
            with closing(sqlite3.connect(db)) as connection:
                connection.execute(
                    "INSERT INTO native_jobs(url,filename,path,status,validator,origin) "
                    "VALUES(?,?,?,'paused','W/\"weak\"','manual')",
                    (f"http://127.0.0.1:{server.server_port}/full",
                     target.name, str(target)))
                connection.commit()
            self.assertEqual(subprocess.run(
                (str(EXE), "--resume", "1", str(db)),
                timeout=20).returncode, 0)
            self.assertEqual(target.read_bytes(), BODY)
