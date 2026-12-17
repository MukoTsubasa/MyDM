"""Windows Shell icon extraction and PNG decoding."""

import base64
import os
import sys
import tempfile
import tkinter as tk
import unittest

from app.windows_icons import associated_icon_png


@unittest.skipUnless(sys.platform == "win32", "Windows Shell associations")
class WindowsIconTests(unittest.TestCase):
    def test_extension_and_actual_file_return_transparent_pngs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sample.zip")
            with open(path, "wb") as output:
                output.write(b"")
            for target in ("sample.zip", path):
                data = associated_icon_png(target)
                self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
                root = tk.Tk()
                try:
                    image = tk.PhotoImage(data=base64.b64encode(data),
                                          format="png")
                    self.assertEqual((image.width(), image.height()), (20, 20))
                    del image
                finally:
                    root.destroy()

    def test_missing_association_falls_back_cleanly(self):
        self.assertIsNone(associated_icon_png("sample.xyz", size=0))

    def test_indirect_media_association_is_not_generic_page(self):
        from app.windows_icons import _packaged_icon_png
        media = _packaged_icon_png(".mp4", 20)
        if media is None:
            self.skipTest("No packaged video association on this Windows machine")
        self.assertEqual(media, associated_icon_png("sample.mp4"))
        self.assertNotEqual(media, associated_icon_png("sample.unassociated_mydm"))
