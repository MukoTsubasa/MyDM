"""Legacy ``<download>.json`` sidecars must be removed, not new ones created."""

import json
import os
import tempfile
import unittest

from core.utils import cleanup_metadata_sidecars


class SidecarCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _sidecar(self, folder, name):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as output:
            json.dump({"url": "https://example.test/file", "final_url": "",
                       "etag": "", "size": 10}, output)
        return path

    def test_removes_only_mydm_sidecars(self):
        with open(os.path.join(self.root, "movie.mp4"), "wb") as output:
            output.write(b"data")
        old = self._sidecar(self.root, "movie.mp4.json")
        # A genuine downloaded JSON file must be left alone.
        genuine = os.path.join(self.root, "notes.json")
        with open(genuine, "w", encoding="utf-8") as output:
            json.dump({"hello": "world"}, output)
        self.assertEqual(cleanup_metadata_sidecars([self.root]), 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isfile(genuine))

    def test_real_json_download_sidecar_is_removed_but_file_kept(self):
        real = os.path.join(self.root, "data.json")
        with open(real, "w", encoding="utf-8") as output:
            json.dump({"user": "data"}, output)
        sidecar = self._sidecar(self.root, "data.json.json")
        self.assertEqual(cleanup_metadata_sidecars([self.root, self.root]), 1)
        self.assertTrue(os.path.isfile(real))
        self.assertFalse(os.path.exists(sidecar))

    def test_unrelated_json_with_matching_base_is_kept(self):
        with open(os.path.join(self.root, "readme.txt"), "w", encoding="utf-8") as output:
            output.write("hello")
        unrelated = os.path.join(self.root, "readme.txt.json")
        with open(unrelated, "w", encoding="utf-8") as output:
            json.dump({"note": "keep me"}, output)
        self.assertEqual(cleanup_metadata_sidecars([self.root]), 0)
        self.assertTrue(os.path.isfile(unrelated))

    def test_partial_metadata_shaped_json_is_not_deleted(self):
        with open(os.path.join(self.root, "sample.bin"), "wb") as output:
            output.write(b"data")
        genuine = os.path.join(self.root, "sample.bin.json")
        with open(genuine, "w", encoding="utf-8") as output:
            json.dump({"url": "https://example.test", "size": 4}, output)
        self.assertEqual(cleanup_metadata_sidecars([self.root]), 0)
        self.assertTrue(os.path.isfile(genuine))


if __name__ == "__main__":
    unittest.main()
