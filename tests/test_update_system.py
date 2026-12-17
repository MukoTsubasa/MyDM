import hashlib
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app import updater
from app.version import is_newer, parse_version


class VersionTests(unittest.TestCase):
    def test_numeric_version_comparison(self):
        self.assertEqual(parse_version("1.2.10"), (1, 2, 10))
        self.assertTrue(is_newer("1.0.10", "1.0.9"))
        self.assertFalse(is_newer("1.0.0", "1.0.0"))
        self.assertFalse(is_newer("0.9.9", "1.0.0"))


class UpdateFeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.feed = os.path.join(self.tmp.name, "latest.json")
        self.payload = b"MyDM beta package"
        self.package = os.path.join(self.tmp.name, "MyDM-1.0.1.zip")
        with open(self.package, "wb") as output:
            output.write(self.payload)
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.manifest = {
            "schema": 1, "channel": "beta", "version": "1.0.1",
            "package": "MyDM-1.0.1.zip", "sha256": self.digest,
            "size": len(self.payload), "notes": "test release",
        }
        self._write(self.manifest)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, data):
        with open(self.feed, "w", encoding="utf-8") as output:
            json.dump(data, output)

    def test_check_returns_validated_update(self):
        result = updater.check(self.feed, "beta", "1.0.0")
        self.assertEqual(result["version"], "1.0.1")
        self.assertEqual(result["sha256"], self.digest)

    def test_check_ignores_other_channels_and_old_versions(self):
        self.assertIsNone(updater.check(self.feed, "stable", "1.0.0"))
        self.assertIsNone(updater.check(self.feed, "beta", "1.0.1"))

    def test_check_rejects_invalid_hash(self):
        self.manifest["sha256"] = "g" * 64
        self._write(self.manifest)
        with self.assertRaises(updater.UpdateError):
            updater.check(self.feed, "beta", "1.0.0")

    def test_package_path_ignores_traversal(self):
        self.manifest["package"] = "..\\..\\evil.zip"
        self._write(self.manifest)
        result = updater.check(self.feed, "beta", "1.0.0")
        self.assertEqual(updater.package_path(result, self.feed),
                         os.path.join(self.tmp.name, "evil.zip"))

    def test_stage_package_verifies_copy(self):
        with patch.object(updater, "UPDATES_DIR", os.path.join(self.tmp.name, "updates")):
            result = updater.check(self.feed, "beta", "1.0.0")
            staged = updater.stage_package(result, self.feed)
            self.assertTrue(os.path.isfile(staged))
            with open(staged, "rb") as source:
                self.assertEqual(source.read(), self.payload)
            self.manifest["sha256"] = "0" * 64
            bad = dict(result, sha256="0" * 64)
            with self.assertRaises(updater.UpdateError):
                updater.stage_package(bad, self.feed)

    def test_launch_passes_frozen_arguments(self):
        result = updater.check(self.feed, "beta", "1.0.0")
        result["old_version"] = "1.0.0"
        with patch.object(updater.subprocess, "Popen") as popen, \
             patch.object(updater.sys, "platform", "linux"):
            updater.launch(result, self.package, r"C:\Apps\MyDM", 1234,
                           r"C:\Updater\MyDMUpdater.exe")
        arguments = popen.call_args.args[0]
        self.assertEqual(arguments[0], r"C:\Updater\MyDMUpdater.exe")
        self.assertIn("--pid", arguments)
        self.assertIn("1234", arguments)
        self.assertIn(result["sha256"], arguments)


if __name__ == "__main__":
    unittest.main()
