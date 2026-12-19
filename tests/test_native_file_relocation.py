"""S10b: drag-out of completed download files and adoption of moved files.

Python reference: app/main.py _file_drag_init/_file_drag_end (2498-2555) and
app/windows_drag.py FileLocation/relocated_path. Explorer owns the file move;
MyDM keeps a handle open across the drag, reads the handle's CURRENT path
afterwards and records it only when the source vanished and the handle path is
a different existing file. MyDM never moves or deletes the file.

The pure path helpers in native/file_relocation.h are compiled with Zig and
checked directly. Source invariants pin the OLE/CF_HDROP wiring and the guarded
database transaction in native/main.cpp. Database adoption runs through the
``--s10b-adopt`` hook of an isolated native build supplied through
``MYDM_NATIVE_TEST_EXE`` (never ``native/out``). An actual Explorer drag/drop
cannot be automated end-to-end: the OLE loop, the drop target's own file
operation and the post-drop handle path are covered only by these invariants
plus the pure/DB tests.
"""

import os
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))

HARNESS = r"""
#include "file_relocation.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace file_relocation;

int main() {
    // Extended-length prefixes returned by GetFinalPathNameByHandleW.
    assert(strip_extended_prefix(L"\\\\?\\C:\\dl\\a.bin") == L"C:\\dl\\a.bin");
    assert(strip_extended_prefix(L"\\\\?\\UNC\\server\\share\\a.bin") ==
           L"\\\\server\\share\\a.bin");
    assert(strip_extended_prefix(L"C:\\dl\\a.bin") == L"C:\\dl\\a.bin");
    // Comparison identity folds case, separators and duplicate separators.
    assert(same_path(L"C:\\Downloads\\File.BIN", L"c:/downloads/file.bin"));
    assert(same_path(L"\\\\?\\C:\\Downloads\\File.BIN",
                     L"C:\\Downloads\\file.bin"));
    assert(!same_path(L"C:\\Downloads\\a.bin", L"C:\\Downloads\\b.bin"));
    assert(!same_path(L"", L"C:\\Downloads\\a.bin"));
    // Filename/directory split for path+filename adoption.
    assert(filename_of(L"C:\\dl\\a.bin") == L"a.bin");
    assert(filename_of(L"C:/dl/a.bin") == L"a.bin");
    assert(filename_of(L"C:\\dl") == L"dl");
    assert(directory_of(L"C:\\dl\\a.bin") == L"C:\\dl");
    assert(directory_of(L"C:/dl/a.bin") == L"C:/dl");
    assert(directory_of(L"relative.bin") == L"");
    // Only a vanished source and a different existing handle path prove a
    // move (Python relocated_path).
    assert(!relocated_path(L"C:\\dl\\a.bin", L"C:\\dl\\a.bin",
                           true, true).has_value());  // copy: source stays
    assert(!relocated_path(L"C:\\dl\\a.bin", L"", false, false).has_value());
    assert(!relocated_path(L"C:\\dl\\a.bin", L"C:\\other\\a.bin",
                           false, false).has_value());  // not a file
    assert(!relocated_path(L"C:\\dl\\a.bin", L"c:\\dl\\A.BIN",
                           false, true).has_value());  // same file
    auto moved = relocated_path(L"C:\\dl\\a.bin", L"C:\\other\\a.bin",
                                false, true);
    assert(moved && *moved == L"C:\\other\\a.bin");
    std::cout << "ok\n";
    return 0;
}
"""


def slice_between(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


class PathHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("zig"):
            raise unittest.SkipTest("zig C++ compiler is required")
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-s10b-paths-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "relocation.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "relocation.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def test_normalization_and_relocation_decision(self):
        result = subprocess.run([str(self.exe)], capture_output=True,
                                text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")


class DragSourceInvariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = MAIN.read_text(encoding="utf-8", errors="replace")
        cls.text = text
        cls.drag = slice_between(
            text, "// S10b: drag-out of completed download files",
            "LRESULT CALLBACK window_proc")
        cls.adopt = slice_between(
            text, "    // S10b: Explorer already moved a completed file",
            "    bool set_prepared_identity(")

    def test_ole_initialized_once_and_uninitialized(self):
        self.assertIn("OleInitialize(nullptr)", self.text)
        self.assertGreaterEqual(self.text.count("OleUninitialize()"), 2)
        self.assertNotIn("CoInitialize", self.drag)

    def test_cf_hdrop_drag_source(self):
        self.assertIn("class FileDropData final : public IDataObject", self.drag)
        self.assertIn("class FileDropSource final : public IDropSource", self.drag)
        self.assertIn("CF_HDROP", self.drag)
        self.assertIn("DROPFILES", self.drag)
        self.assertIn("drop->fWide = TRUE;", self.drag)
        self.assertIn("DoDragDrop(data, source, "
                      "DROPEFFECT_COPY | DROPEFFECT_MOVE", self.drag)
        self.assertIn("DRAGDROP_S_DROP", self.drag)
        self.assertIn("DRAGDROP_S_CANCEL", self.drag)

    def test_handles_opened_and_closed(self):
        self.assertIn("FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE",
                      self.drag)
        self.assertIn("GetFinalPathNameByHandleW", self.drag)
        self.assertIn("file_relocation::strip_extended_prefix", self.drag)
        self.assertIn("CloseHandle(file.handle)", self.drag)
        # The handle is read before it is closed and the list is refreshed.
        self.assertIn("finish_file_drag(app);", self.drag)
        self.assertIn("app->refresh();", self.drag)

    def test_only_completed_jobs_with_existing_files(self):
        self.assertIn('row.status != L"completed"', self.drag)
        self.assertIn("GetFileAttributesW(row.path.c_str())", self.drag)
        self.assertIn("INVALID_HANDLE_VALUE", self.drag)

    def test_drag_never_moves_or_deletes_files(self):
        for forbidden in ("MoveFile", "CopyFile", "DeleteFile",
                          "RemoveDirectory", "SHFileOperation"):
            self.assertNotIn(forbidden, self.drag, forbidden)

    def test_missing_file_warns(self):
        self.assertIn("Could not locate ", self.drag)
        self.assertIn("moved file(s)", self.drag)
        self.assertIn("Use Move/Rename to update the saved location.", self.drag)
        self.assertIn("MB_ICONWARNING", self.drag)

    def test_drag_in_path_is_untouched(self):
        self.assertIn("DragAcceptFiles(hwnd, TRUE);", self.text)
        self.assertIn("case WM_DROPFILES:", self.text)
        self.assertIn("DragQueryFileW", self.text)

    def test_begin_drag_is_wired_to_the_list(self):
        self.assertIn("notice->idFrom == ID_LIST && "
                      "notice->code == LVN_BEGINDRAG", self.text)
        self.assertIn("begin_file_drag(app, drag->iItem);", self.text)

    def test_adoption_is_one_guarded_transaction(self):
        self.assertIn("BEGIN IMMEDIATE", self.adopt)
        self.assertIn("SELECT status,path FROM native_jobs WHERE id=?",
                      self.adopt)
        self.assertIn('wide(text(st, 0)) == L"completed"', self.adopt)
        self.assertIn("file_relocation::same_path(stored_path, source)",
                      self.adopt)
        self.assertIn('"UPDATE native_jobs SET path=?1,filename=?2 "',
                      self.adopt)
        self.assertIn('"WHERE id=?3 AND path=?4 AND status=\'completed\'"',
                      self.adopt)
        self.assertIn("sqlite3_changes(db) == 1", self.adopt)
        self.assertIn("COMMIT", self.adopt)
        self.assertIn("ROLLBACK", self.adopt)
        # Only path and filename are written; nothing else in the row changes.
        for untouched in ("SET status", "done=", "size=", "queue=",
                          "category=", "validator="):
            self.assertNotIn(untouched, self.adopt, untouched)


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "isolated native build not supplied")
class AdoptionRuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mydm-s10b-adopt-")
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.db = self.root / "native.sqlite3"
        # The hook opens the Store, which creates/migrates the schema.
        run = self.invoke(0, self.root / "missing.bin",
                          self.root / "also-missing.bin")
        self.assertEqual(run.returncode, 4, run.stdout + run.stderr)
        # Store's queue repair clears completed jobs from ordinary queues;
        # a sync queue keeps the persisted queue name so its preservation
        # across adoption is actually exercised.
        self.execute(
            "INSERT OR IGNORE INTO native_queues(name,max_active,running,kind) "
            "VALUES('Night',1,0,'sync')")

    def invoke(self, job, source, destination):
        return subprocess.run(
            (str(EXE), "--s10b-adopt", str(self.db), str(job), str(source),
             str(destination)),
            capture_output=True, text=True, timeout=60)

    def execute(self, sql, parameters=()):
        with closing(sqlite3.connect(self.db)) as connection:
            cursor = connection.execute(sql, parameters)
            connection.commit()
            return cursor

    def insert_job(self, path, status="completed", **overrides):
        values = {
            "url": "https://example.test/file.bin",
            "filename": pathlib.Path(path).name,
            "path": str(path),
            "status": status,
            "size": 1000,
            "done": 1000,
            "validator": '"etag-1"',
            "queue": "Night",
            "category": "Video",
            "description": "kept description",
            "source_url": "https://example.test/page",
            "prompt_kind": "",
            "created_at": 123,
        }
        values.update(overrides)
        columns = ",".join(values)
        marks = ",".join("?" * len(values))
        return self.execute(
            f"INSERT INTO native_jobs({columns}) VALUES({marks})",
            tuple(values.values())).lastrowid

    def row(self, job):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(
                "SELECT id,url,filename,path,status,size,done,validator,queue,"
                "category,description,source_url,prompt_kind,created_at "
                "FROM native_jobs WHERE id=?", (job,)).fetchone()

    def make_file(self, name, content=b"payload"):
        path = self.root / name
        path.write_bytes(content)
        return path

    def test_moved_file_updates_path_and_filename_atomically(self):
        original = self.make_file("old.bin")
        job = self.insert_job(original)
        before = self.row(job)
        moved = self.root / "sub" / "new-name.bin"
        moved.parent.mkdir()
        os.replace(original, moved)
        run = self.invoke(job, original, moved)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "adopted")
        after = self.row(job)
        self.assertEqual(after[3], str(moved))
        self.assertEqual(after[2], "new-name.bin")
        # Everything except path/filename is preserved.
        self.assertEqual(after[:2] + after[4:], before[:2] + before[4:])
        # A second run with the stale source changes nothing.
        again = self.invoke(job, original, moved)
        self.assertEqual(again.returncode, 4, again.stdout + again.stderr)
        self.assertEqual(again.stdout.strip(), "no-change")
        self.assertEqual(self.row(job), after)

    def test_wrong_row_or_path_is_noop(self):
        first = self.make_file("first.bin")
        second = self.make_file("second.bin")
        job = self.insert_job(first)
        other = self.insert_job(second)
        moved = self.root / "moved-first.bin"
        os.replace(first, moved)
        before = (self.row(job), self.row(other))
        wrong_row = self.invoke(other, first, moved)
        self.assertEqual(wrong_row.returncode, 4)
        self.assertEqual(wrong_row.stdout.strip(), "no-change")
        wrong_path = self.invoke(job, self.root / "never-existed.bin", moved)
        self.assertEqual(wrong_path.returncode, 4)
        self.assertEqual((self.row(job), self.row(other)), before)

    def test_missing_file_is_noop(self):
        original = self.make_file("gone.bin")
        job = self.insert_job(original)
        before = self.row(job)
        vanished = self.root / "vanished.bin"
        os.replace(original, vanished)
        run = self.invoke(job, original, self.root / "unknown.bin")
        self.assertEqual(run.returncode, 4, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "no-change")
        self.assertEqual(self.row(job), before)

    def test_active_job_is_not_adopted(self):
        original = self.make_file("active.bin")
        job = self.insert_job(original, status="downloading")
        before = self.row(job)
        moved = self.root / "moved-active.bin"
        os.replace(original, moved)
        run = self.invoke(job, original, moved)
        self.assertEqual(run.returncode, 4)
        self.assertEqual(self.row(job), before)

    def test_destination_owned_by_another_row_rolls_back(self):
        first = self.make_file("first.bin")
        second = self.make_file("second.bin")
        job = self.insert_job(first)
        other = self.insert_job(second)
        before = (self.row(job), self.row(other))
        os.replace(first, second)  # now second's path exists, first is gone
        run = self.invoke(job, first, second)
        self.assertEqual(run.returncode, 4, run.stdout + run.stderr)
        self.assertEqual((self.row(job), self.row(other)), before)


if __name__ == "__main__":
    unittest.main()
