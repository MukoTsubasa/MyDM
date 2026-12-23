"""Actual worker JS to actual standalone host, with Chromium Port emulated."""
import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing


ROOT = pathlib.Path(__file__).resolve().parents[1]
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE") or ROOT / "native/out/MyDMNative.exe")
NODE = shutil.which("node")


@unittest.skipUnless(os.name == "nt" and EXE.is_file() and NODE, "native preview and Node required")
class NativeExtensionBridgeTests(unittest.TestCase):
    def test_extension_explicit_enqueue_is_captured_and_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            env = dict(os.environ, APPDATA=temp, LOCALAPPDATA=temp, USERPROFILE=temp)
            result = subprocess.run([NODE, ROOT / "tests/native_extension_bridge.js",
                                     EXE, ROOT / "extension/background.js"],
                                    cwd=temp, env=env, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            reply = json.loads(result.stdout)
            self.assertEqual(reply["filename"], "café.bin")
            db = pathlib.Path(temp) / "MyDM/native-preview.sqlite3"
            with closing(sqlite3.connect(db)) as conn:
                rows = conn.execute(
                    "SELECT capture_id,origin,filename,url,status,prompt_kind "
                    "FROM native_jobs").fetchall()
            self.assertEqual(rows, [(
                reply["captureId"], "captured", "café.bin",
                "https://example.invalid/file.bin", "awaiting", "file_info")])
