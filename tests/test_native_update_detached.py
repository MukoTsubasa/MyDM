"""Detached-updater end-to-end tests for native/detached_updater_main.cpp.

Compiles the standalone detached updater with zig c++ (the exact
production build line, minus the output path) plus tiny `--self-test`
stub exes, then drives the real binary against temp dirs: a staged zip
carrying the stub as MyDM.exe, parent-made exe/db backups, a dummy live
target exe/db, and a dead pid. Scenarios cover the success path
(wait -> hash -> backups -> extract -> rename -> health) and each
distinct failure exit class (usage, plan, pid wait, staged hash,
missing backups, extraction, health rollback). Nothing touches the
installed Beta, the installer, native/main.cpp or native/build.ps1.
Elevation is the parent's job and is not exercised here.
"""

import hashlib
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]

STUB_GOOD = r"""
#include <stdio.h>
int main(int argc, char** argv) {
    if (argc >= 3) {
        FILE* f = fopen(argv[2], "wb");
        if (!f) return 4;
        fputs("fake-health-db", f);
        fclose(f);
    }
    return 0;
}
"""
# Exits 0 but never creates the health db -> health step must fail.
STUB_BAD = r"""
int main(int argc, char** argv) { (void)argc; (void)argv; return 0; }
"""

OLD_EXE = b"OLD-EXE-MYDM-1.0.2-" + b"x" * 2048
LIVE_DB = b"LIVE-DB-CONTENT-v2-" + b"l" * 256
BACKUP_DB = b"BACKUP-DB-CONTENT-v1-" + b"b" * 256


def zip_bytes(payload, entry_name="MyDM.exe"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, payload)
    return buf.getvalue()


def dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    pid = proc.pid
    assert proc.wait(timeout=30) == 0
    return pid


@unittest.skipUnless(shutil.which("zig") and os.name == "nt",
                     "zig C++ compiler + Windows are required")
class NativeUpdateDetachedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-detached-")
        cls.addClassCleanup(cls.temp.cleanup)
        base = pathlib.Path(cls.temp.name)
        # The exact standalone build line (output path aside):
        #   zig c++ -std=c++17 -O2 -I native
        #       native/detached_updater_main.cpp
        #       -o <out>/MyDMDetachedUpdater.exe -municode -lbcrypt
        cls.exe = base / "MyDMDetachedUpdater.exe"
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O2", "-I", str(ROOT / "native"),
             str(ROOT / "native" / "detached_updater_main.cpp"),
             "-o", str(cls.exe), "-municode", "-lbcrypt"],
            capture_output=True, text=True, timeout=300, check=False)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        stubs = {}
        for name, source_text in (("good", STUB_GOOD), ("bad", STUB_BAD)):
            src = base / f"stub_{name}.c"
            exe = base / f"stub_{name}.exe"
            src.write_text(source_text, encoding="utf-8")
            built = subprocess.run(
                ["zig", "cc", "-O0", str(src), "-o", str(exe)],
                capture_output=True, text=True, timeout=180, check=False)
            if built.returncode:
                raise AssertionError(built.stdout + built.stderr)
            stubs[name] = exe.read_bytes()
        cls.stub_good = stubs["good"]
        cls.stub_bad = stubs["bad"]

    def make_case(self, payload, entry_name="MyDM.exe", raw_package=None,
                  with_backups=True):
        td = tempfile.TemporaryDirectory(prefix="mydm-detached-case-")
        self.addCleanup(td.cleanup)
        root = pathlib.Path(td.name)
        (root / "install").mkdir()
        (root / "staging").mkdir()
        (root / "backups").mkdir()
        cases = {"root": root}
        cases["target"] = root / "install" / "MyDM.exe"
        cases["target"].write_bytes(OLD_EXE)
        cases["live_db"] = root / "install" / "state.sqlite3"
        cases["live_db"].write_bytes(LIVE_DB)
        cases["staged"] = root / "staging" / "MyDM-1.1.0.zip"
        pkg = raw_package if raw_package is not None else zip_bytes(
            payload, entry_name)
        cases["staged"].write_bytes(pkg)
        cases["package_sha256"] = hashlib.sha256(pkg).hexdigest()
        cases["backup_exe"] = root / "backups" / "MyDM-backup.exe"
        cases["backup_db"] = root / "backups" / "MyDM-backup.sqlite3.bak"
        if with_backups:
            cases["backup_exe"].write_bytes(OLD_EXE)
            cases["backup_db"].write_bytes(BACKUP_DB)
        cases["health_db"] = root / "staging" / "updater-health.sqlite3"
        return cases

    def run_detached(self, cases, pid=None, sha=True, extra=(),
                     target_db=True):
        argv = [
            str(self.exe),
            "--pid", str(pid if pid is not None else dead_pid()),
            "--staged", str(cases["staged"]),
            "--target", str(cases["target"]),
            "--backup-exe", str(cases["backup_exe"]),
            "--backup-db", str(cases["backup_db"]),
            "--health-db", str(cases["health_db"]),
        ]
        if target_db:
            argv += ["--target-db", str(cases["live_db"])]
        if sha is True:
            argv += ["--sha256", cases["package_sha256"]]
        elif sha:
            argv += ["--sha256", sha]
        argv += list(extra)
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=120, check=False)

    def test_success_wait_hash_extract_rename_health(self):
        cases = self.make_case(self.stub_good)
        result = self.run_detached(cases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(cases["target"].read_bytes(), self.stub_good)
        self.assertEqual(cases["health_db"].read_bytes(), b"fake-health-db")
        # Live db untouched on success; staged zip left for the parent.
        self.assertEqual(cases["live_db"].read_bytes(), LIVE_DB)
        self.assertTrue(cases["staged"].exists())
        steps = [line for line in result.stderr.splitlines()
                 if "step " in line]
        kinds = [line.split("step ", 1)[1].split(" ")[0] for line in steps]
        self.assertEqual(kinds, [
            "wait_for_pid_exit", "verify_staged_hash",
            "require_parent_backups", "extract_payload_exe",
            "rename_into_place", "health_self_test",
        ])

    def test_usage_unknown_flag_exit2(self):
        cases = self.make_case(self.stub_good)
        result = self.run_detached(cases, extra=["--bogus", "x"])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unknown_flag", result.stderr)
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)

    def test_missing_sha256_plan_refused_exit3(self):
        cases = self.make_case(self.stub_good)
        result = self.run_detached(cases, sha=False)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("plan_refused", result.stderr)
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)

    def test_staged_hash_mismatch_exit5(self):
        cases = self.make_case(self.stub_good)
        wrong = hashlib.sha256(b"not the package").hexdigest()
        result = self.run_detached(cases, sha=wrong)
        self.assertEqual(result.returncode, 5, result.stderr)
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)
        self.assertEqual(cases["live_db"].read_bytes(), LIVE_DB)

    def test_missing_parent_backups_exit6(self):
        cases = self.make_case(self.stub_good, with_backups=False)
        result = self.run_detached(cases)
        self.assertEqual(result.returncode, 6, result.stderr)
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)

    def test_pid_still_running_exit4(self):
        cases = self.make_case(self.stub_good)
        result = self.run_detached(
            cases, pid=os.getpid(), extra=["--wait-timeout-ms", "300"])
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)

    def test_extract_failures_exit7(self):
        # Zip without the payload exe.
        cases = self.make_case(self.stub_good, entry_name="readme.txt")
        result = self.run_detached(cases)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertIn("payload_not_found", result.stderr)
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)
        self.assertFalse(
            pathlib.Path(str(cases["staged"]) + ".extracted.exe").exists())
        # Non-ZIP staged file with a matching hash: still extraction's
        # job to refuse it (exit 7), never a direct rename.
        cases2 = self.make_case(b"", raw_package=self.stub_good)
        result2 = self.run_detached(cases2)
        self.assertEqual(result2.returncode, 7, result2.stderr)
        self.assertEqual(cases2["target"].read_bytes(), OLD_EXE)

    def test_health_failure_rolls_back_exe_and_db_exit9(self):
        cases = self.make_case(self.stub_bad)
        result = self.run_detached(cases)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertIn("rolled_back", result.stderr)
        # Exe restored from --backup-exe, live db from --backup-db.
        self.assertEqual(cases["target"].read_bytes(), OLD_EXE)
        self.assertEqual(cases["live_db"].read_bytes(), BACKUP_DB)

    def test_exit_codes_distinct_per_failure_class(self):
        # One compact sweep asserting the documented distinct codes
        # without repeating the full scenario assertions above.
        codes = {}
        cases = self.make_case(self.stub_good)
        codes["usage"] = self.run_detached(
            cases, extra=["--bogus", "x"]).returncode
        codes["plan"] = self.run_detached(cases, sha=False).returncode
        codes["hash"] = self.run_detached(
            cases, sha="0" * 64).returncode
        codes["wait"] = self.run_detached(
            cases, pid=os.getpid(),
            extra=["--wait-timeout-ms", "200"]).returncode
        missing = self.make_case(self.stub_good, with_backups=False)
        codes["backups"] = self.run_detached(missing).returncode
        badzip = self.make_case(self.stub_good, entry_name="other.txt")
        codes["extract"] = self.run_detached(badzip).returncode
        unhealthy = self.make_case(self.stub_bad)
        codes["health"] = self.run_detached(unhealthy).returncode
        self.assertEqual(codes, {
            "usage": 2, "plan": 3, "wait": 4, "hash": 5,
            "backups": 6, "extract": 7, "health": 9,
        })
        self.assertEqual(len(set(codes.values())), len(codes))


if __name__ == "__main__":
    unittest.main()
