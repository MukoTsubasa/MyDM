"""Cross-volume finished-file move (Win32 error 17), no real volumes.

The orchestration lives in native/file_relocation.h as a pure template over an
Ops policy, so a fake in-memory filesystem exercises every branch. The Win32 Ops
and publish_completed_partial wiring in native/main.cpp are pinned by source
invariants; the actual cross-volume copy needs two real volumes and is a
Windows-only manual check.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "file_relocation.h"
#include <cassert>
#include <iostream>
#include <map>
#include <set>
#include <string>
#include <vector>

using namespace file_relocation;

struct FakeOps {
    std::set<std::wstring> files;
    std::map<std::wstring, unsigned long long> sizes;
    std::vector<std::wstring> log;
    bool cross_volume = false;
    bool fail_copy = false;
    bool shrink_copy = false;
    bool fail_remove = false;
    bool dst_appears_before_rename = false;
    unsigned long copy_error = 5;
    unsigned long error = 0;

    bool move(const std::wstring& src, const std::wstring& dst) {
        log.push_back(L"move");
        if (!files.count(src)) { error = 2; return false; }       // not found
        if (files.count(dst)) { error = 183; return false; }      // already exists
        const bool is_temp = src.find(L".mydm-tmp") != std::wstring::npos;
        if (cross_volume && !is_temp) { error = 17; return false; } // NOT_SAME_DEVICE
        if (is_temp && dst_appears_before_rename && !files.count(dst))
            files.insert(dst); // a competitor created the target mid-flight
        if (files.count(dst)) { error = 183; return false; }
        sizes[dst] = sizes[src];
        files.erase(src);
        files.insert(dst);
        return true;
    }
    bool copy(const std::wstring& src, const std::wstring& dst) {
        log.push_back(L"copy");
        if (!files.count(src)) { error = 2; return false; }
        if (files.count(dst)) { error = 80; return false; }       // FILE_EXISTS
        if (fail_copy) { error = copy_error; return false; }
        files.insert(dst);
        sizes[dst] = shrink_copy && sizes[src] ? sizes[src] - 1 : sizes[src];
        return true;
    }
    bool flush(const std::wstring& path) { log.push_back(L"flush"); return files.count(path) != 0; }
    bool exists(const std::wstring& path) { return files.count(path) != 0; }
    unsigned long long size(const std::wstring& path) {
        return sizes.count(path) ? sizes[path] : 0;
    }
    bool remove(const std::wstring& path) {
        log.push_back(L"remove");
        if (fail_remove) { error = 5; return false; }
        files.erase(path);
        sizes.erase(path);
        return true;
    }
    unsigned long last_error() const { return error; }
    int count(const std::wstring& op) const {
        int n = 0;
        for (const auto& entry : log) if (entry == op) ++n;
        return n;
    }
};

int main() {
    // Error classification.
    assert(classify_move_error(0) == MoveErrorClass::none);
    assert(classify_move_error(17) == MoveErrorClass::cross_volume);
    assert(classify_move_error(112) == MoveErrorClass::disk_full);
    assert(classify_move_error(39) == MoveErrorClass::disk_full);
    assert(classify_move_error(5) == MoveErrorClass::io);
    // Bounded messages never contain a path.
    std::wstring io_msg = move_failure_message(MoveErrorClass::io, 5);
    assert(io_msg == L"could not move the finished file into place (error 5)");
    assert(io_msg.find(L"\\") == std::wstring::npos && io_msg.find(L":") == std::wstring::npos);
    assert(move_failure_message(MoveErrorClass::disk_full, 112) ==
           L"not enough free disk space");
    assert(std::wstring(move_error_code(MoveErrorClass::disk_full)) == L"DISK");
    assert(std::wstring(move_error_code(MoveErrorClass::io)) == L"IO");

    // Temp sibling is unique and stays next to the destination.
    assert(temp_sibling(L"C:\\dl\\a.bin", 0) == L"C:\\dl\\a.bin.mydm-tmp");
    assert(temp_sibling(L"C:\\dl\\a.bin", 2) == L"C:\\dl\\a.bin.mydm-tmp-2");

    // 1. Same-volume success path unchanged: no copy.
    {
        FakeOps ops;
        ops.files = {L"C:\\tmp\\p.bin"};
        ops.sizes[L"C:\\tmp\\p.bin"] = 100;
        auto r = move_across_volumes(L"C:\\tmp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::moved && !r.source_kept);
        assert(ops.count(L"copy") == 0);
        assert(ops.files.count(L"C:\\dl\\a.bin") && !ops.files.count(L"C:\\tmp\\p.bin"));
    }
    // 2. ERROR_NOT_SAME_DEVICE -> copy + rename + delete source.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.files = {L"D:\\temp\\p.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::copied && !r.source_kept && !r.temp_left);
        assert(ops.count(L"copy") == 1 && ops.count(L"flush") == 1);
        assert(ops.files.count(L"C:\\dl\\a.bin"));
        assert(ops.sizes[L"C:\\dl\\a.bin"] == 100);
        assert(!ops.files.count(L"D:\\temp\\p.bin"));
        assert(!ops.files.count(L"C:\\dl\\a.bin.mydm-tmp"));
    }
    // 3. Existing target is never overwritten.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.files = {L"D:\\temp\\p.bin", L"C:\\dl\\a.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        ops.sizes[L"C:\\dl\\a.bin"] = 42;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::failed && r.source_kept);
        assert(ops.sizes[L"C:\\dl\\a.bin"] == 42);            // untouched
        assert(ops.files.count(L"D:\\temp\\p.bin"));          // partial kept
    }
    // 3b. Target appears between copy and rename: rename refuses it.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.dst_appears_before_rename = true;
        ops.files = {L"D:\\temp\\p.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::failed && r.source_kept && !r.temp_left);
        assert(ops.files.count(L"D:\\temp\\p.bin"));
        assert(!ops.files.count(L"C:\\dl\\a.bin.mydm-tmp"));
    }
    // 4. Failed copy leaves the partial intact and no temp behind.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.fail_copy = true;
        ops.files = {L"D:\\temp\\p.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::failed && r.source_kept && !r.temp_left);
        assert(r.error == MoveErrorClass::io);
        assert(ops.files.count(L"D:\\temp\\p.bin") && ops.files.size() == 1);
    }
    // 5. Disk full maps to DISK, keeps the source, removes the temp.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.fail_copy = true;
        ops.copy_error = 112;
        ops.files = {L"D:\\temp\\p.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.error == MoveErrorClass::disk_full);
        assert(ops.files.count(L"D:\\temp\\p.bin") && ops.files.size() == 1);
        assert(std::wstring(move_error_code(r.error)) == L"DISK");
    }
    // 6. Size mismatch (short copy) is refused, temp removed, source kept.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.shrink_copy = true;
        ops.files = {L"D:\\temp\\p.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::failed && r.source_kept && !r.temp_left);
        assert(!ops.files.count(L"C:\\dl\\a.bin"));
        assert(ops.files.count(L"D:\\temp\\p.bin"));
    }
    // 7. A pre-existing temp sibling forces a unique name.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.files = {L"D:\\temp\\p.bin", L"C:\\dl\\a.bin.mydm-tmp"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::copied);
        assert(ops.files.count(L"C:\\dl\\a.bin.mydm-tmp"));   // pre-existing kept
        assert(!ops.files.count(L"C:\\dl\\a.bin.mydm-tmp-1")); // consumed then renamed
        assert(ops.files.count(L"C:\\dl\\a.bin"));
    }
    // 8. A leftover source after a successful publish is reported, not failed.
    {
        FakeOps ops;
        ops.cross_volume = true;
        ops.fail_remove = true;
        ops.files = {L"D:\\temp\\p.bin"};
        ops.sizes[L"D:\\temp\\p.bin"] = 100;
        auto r = move_across_volumes(L"D:\\temp\\p.bin", L"C:\\dl\\a.bin", ops);
        assert(r.result == MoveResult::copied && r.source_kept);
        assert(ops.files.count(L"C:\\dl\\a.bin"));
    }

    std::cout << "ok\n";
    return 0;
}
"""


class CrossVolumeMoveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("zig"):
            raise unittest.SkipTest("zig C++ compiler is required")
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        cls.temp = tempfile.TemporaryDirectory(
            prefix="mydm-cross-volume-",
            dir=isolated if isolated.is_dir() else None)
        source = pathlib.Path(cls.temp.name) / "cross_volume.cpp"
        source.write_text(HARNESS, encoding="utf-8")
        cls.exe = pathlib.Path(cls.temp.name) / "cross_volume.exe"
        try:
            run = subprocess.run(
                [shutil.which("zig"), "c++", "-std=c++20", "-O0", "-Wall",
                 "-Wextra", "-Werror", "-I", str(ROOT / "native"),
                 str(source), "-o", str(cls.exe)],
                capture_output=True, text=True, timeout=360, cwd=cls.temp.name)
            if run.returncode:
                raise AssertionError(run.stdout + run.stderr)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_cross_volume_matrix(self):
        run = subprocess.run([str(self.exe)], capture_output=True, text=True,
                             timeout=15, cwd=self.temp.name)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_main_wiring_uses_the_helper(self):
        text = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        publish = text[text.index("bool publish_completed_partial("):
                       text.index("bool host_pattern_match(")]
        self.assertIn("move_file_across_volumes(", publish)
        self.assertIn("if (code) *code = L\"IO\";", publish)
        # The four finished-file moves go through the helper, never flag-0
        # MoveFileExW directly.
        for marker in ("move_file_across_volumes(row.path, routed, route_detail)",
                       "move_file_across_volumes(row.path, picked, move_detail)"):
            self.assertIn(marker, text)
        # Resume republishes an already-complete partial before transferring.
        self.assertIn("have == expected && done == total", text)


if __name__ == "__main__":
    unittest.main()
