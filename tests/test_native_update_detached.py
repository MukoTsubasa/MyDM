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
import json
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from tests import native_identity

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
    if (argc == 1) {
        FILE* marker = fopen("restart-marker.txt", "wb");
        if (marker) { fputs("restarted", marker); fclose(marker); }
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
            ["zig", "c++", "-std=c++17", "-O2", "-DMYDM_UPDATER_TEST_HANDOFF", "-I", str(ROOT / "native"),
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


    def stamped(self, exe_bytes, version, **changes):
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".exe")
        path = pathlib.Path(handle.name)
        handle.close()
        try:
            path.write_bytes(exe_bytes)
            native_identity.stamp(path, native_identity.identity(version, **changes))
            return path.read_bytes()
        finally:
            path.unlink(missing_ok=True)

    def full_package_bytes(self, version="1.1.0", exe=None, identity=True,
                           missing=(), extra=()):
        exe = exe or self.stub_good
        if identity:
            exe = self.stamped(exe, version)
        members = ["MyDM.exe", "MyDMHost.exe", "MyDMUpdater.exe",
                   "MyDMUninstall.exe"]
        for folder in ("extension", "firefox_extension"):
            members += [f"{folder}/{name}" for name in
                        ("background.js", "content.js", "manifest.json",
                         "popup.html", "popup.js")]
            members += [f"{folder}/icons/icon{size}.png" for size in (16, 32, 48, 128)]
        members += [f"extension/{name}" for name in
                    ("bulk.css", "bulk.html", "bulk.js", "classify.js",
                     "hls-hook.js", "request-watcher.js")]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in members:
                if name in missing:
                    continue
                if name == "MyDM.exe":
                    data = exe
                else:
                    data = b"fixture:" + name.encode()
                zf.writestr(name, data)
            for name in extra:
                zf.writestr(name, b"extra")
        return buf.getvalue()

    def make_full_case(self, package=None, with_backups=True, old_exe=None):
        td = tempfile.TemporaryDirectory(prefix="mydm-full-")
        self.addCleanup(td.cleanup)
        root = pathlib.Path(td.name)
        install = root / "install"
        (install / "extension").mkdir(parents=True)
        (install / "MyDM.exe").write_bytes(
            old_exe if old_exe is not None else self.stamped(self.stub_good, "1.0.2"))
        (install / "extension" / "old.js").write_bytes(b"old-extension")
        (install / "unrelated.txt").write_bytes(b"unrelated-user-file")

        package = package if package is not None else self.full_package_bytes()
        staged = root / "updates" / "MyDM-1.1.0.zip"
        staged.parent.mkdir()
        staged.write_bytes(package)
        cases = {"root": root, "install": install,
                 "target": install / "MyDM.exe", "staged": staged,
                 "package_sha256": hashlib.sha256(package).hexdigest(),
                 "backup_exe": root / "backups" / "MyDM-backup.exe",
                 "backup_db": root / "backups" / "MyDM-backup.sqlite3.bak",
                 "health_db": root / "staging" / "updater-health.sqlite3",
                 "database": root / "data" / "downloads.sqlite3"}
        for key in ("backup_exe", "backup_db"):
            cases[key].parent.mkdir(parents=True, exist_ok=True)
            if with_backups:
                cases[key].write_bytes(b"backup")
        cases["database"].parent.mkdir(parents=True, exist_ok=True)
        cases["database"].write_bytes(b"live-db")
        return cases

    def run_full(self, cases, version="1.1.0", sha=True, extra=(), restart=False):
        argv = [str(self.exe), "--pid", str(dead_pid()),
                "--staged", str(cases["staged"]),
                "--target", str(cases["target"]),
                "--backup-exe", str(cases["backup_exe"]),
                "--backup-db", str(cases["backup_db"]),
                "--health-db", str(cases["health_db"]),
                "--target-db", str(cases["database"]),
                "--full-package", version]
        if sha is True:
            argv += ["--sha256", cases["package_sha256"]]
        elif sha:
            argv += ["--sha256", sha]
        if restart:
            argv.append("--restart")
        argv += list(extra)
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=120, check=False)

    def test_full_package_success_keeps_old_backup(self):
        cases = self.make_full_case()
        old_exe = cases["target"].read_bytes()
        original_zip = cases["staged"].read_bytes()
        result = self.run_full(cases, restart=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"),
                         "1.1.0")
        restart_marker = cases["install"] / "restart-marker.txt"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not restart_marker.exists():
            time.sleep(.1)
        self.assertEqual(restart_marker.read_bytes(), b"restarted")
        self.assertEqual((native_identity.read(cases["install"] / "MyDM.exe") or {}).get("version"),
                         "1.1.0")
        self.assertEqual(cases["database"].read_bytes(), b"live-db")
        self.assertEqual(cases["staged"].read_bytes(), original_zip)
        backups = list(cases["root"].glob("install.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "MyDM.exe").read_bytes(), old_exe)
        self.assertFalse((cases["install"] / "mydm-install.json").exists())
        self.assertEqual((backups[0] / "unrelated.txt").read_bytes(),
                         b"unrelated-user-file")
        self.assertEqual((backups[0] / "extension" / "old.js").read_bytes(),
                         b"old-extension")
        self.assertNotEqual((backups[0] / "MyDM.exe").read_bytes(), self.stub_good)

    def test_full_package_refusals(self):
        cases = self.make_full_case()
        self.assertEqual(self.run_full(cases, sha="0" * 64).returncode, 5)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"), "1.0.2")
        cases = self.make_full_case(self.full_package_bytes(identity=False))
        self.assertEqual(self.run_full(cases).returncode, 3)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"), "1.0.2")
        incomplete = self.full_package_bytes(missing=("MyDMHost.exe",))
        cases = self.make_full_case(incomplete)
        self.assertEqual(self.run_full(cases).returncode, 7)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"), "1.0.2")
        unexpected = self.full_package_bytes(extra=("unexpected.txt",))
        cases = self.make_full_case(unexpected)
        self.assertEqual(self.run_full(cases).returncode, 7)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"), "1.0.2")
        cases = self.make_full_case(with_backups=False)
        self.assertEqual(self.run_full(cases).returncode, 6)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"), "1.0.2")

    def test_full_package_health_failure_restores_old_tree(self):
        package = self.full_package_bytes(exe=self.stub_bad)
        cases = self.make_full_case(package)
        old_exe = cases["target"].read_bytes()
        result = self.run_full(cases, restart=True)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"),
                         "1.0.2")
        restart_marker = cases["install"] / "restart-marker.txt"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not restart_marker.exists():
            time.sleep(.1)
        self.assertEqual(restart_marker.read_bytes(), b"restarted")
        self.assertEqual((cases["install"] / "unrelated.txt").read_bytes(),
                         b"unrelated-user-file")
        self.assertEqual((cases["install"] / "extension" / "old.js").read_bytes(),
                         b"old-extension")
        self.assertEqual(list(cases["root"].glob("install.backup-*")), [])
        self.assertEqual(cases["database"].read_bytes(), b"live-db")

    def test_full_package_locked_stale_health_fails(self):
        cases = self.make_full_case()
        old_exe = cases["target"].read_bytes()
        cases["health_db"].parent.mkdir(parents=True, exist_ok=True)
        cases["health_db"].write_bytes(b"stale")
        with open(cases["health_db"], "rb"):
            result = self.run_full(cases)
        self.assertEqual(result.returncode, 9, result.stderr)
        self.assertEqual((native_identity.read(cases["target"]) or {}).get("version"),
                         "1.0.2")
        self.assertEqual(cases["target"].read_bytes(), old_exe)
        self.assertFalse((cases["install"] / "mydm-install.json").exists())
        self.assertEqual((cases["install"] / "unrelated.txt").read_bytes(),
                         b"unrelated-user-file")


    def test_handoff_argument_builder(self):
        result = subprocess.run([str(self.exe), "--test-handoff"],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn("cwd=C:\\Users\\u\\AppData\\Local\\MyDM\\updater", lines)
        for expected in ("--restart", "--full-package", "1.1.0", "--target-db"):
            self.assertIn("arg=" + expected, lines)
        self.assertTrue(any(line.startswith("refused=Use the setup wizard")
                            for line in lines), result.stdout)

    def test_full_package_rejects_unstamped_pe_with_python_marker(self):
        cases = self.make_full_case()
        cases["target"].write_bytes(self.stub_good)  # real PE, no identity
        (cases["install"] / "mydm-install.json").write_text(json.dumps({
            "product": "MyDM", "version": "1.0.2", "channel": "beta"}))
        before = cases["target"].read_bytes()
        result = self.run_full(cases)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(cases["target"].read_bytes(), before)

    @unittest.skipUnless((ROOT / "native/out/test/staging/MyDMNative-1.0.2").is_dir(),
                         "Build the native test package first")
    def test_full_package_real_staged_app_self_test(self):
        stage = ROOT / "native/out/test/staging/MyDMNative-1.0.2"
        package = ROOT / "native/out/test/MyDMNative-1.0.2.zip"
        cases = self.make_full_case(package.read_bytes())
        shutil.copy2(stage / "MyDM.exe", cases["target"])
        old_exe = cases["target"].read_bytes()
        identity = native_identity.read(cases["target"])
        result = self.run_full(cases, version=identity["version"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(cases["target"].read_bytes(),
                         (stage / "MyDM.exe").read_bytes())
        self.assertTrue(cases["health_db"].is_file())
        self.assertFalse((cases["install"] / "mydm-install.json").exists())
        self.assertEqual(cases["database"].read_bytes(), b"live-db")
        backups = list(cases["root"].glob("install.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "MyDM.exe").read_bytes(), old_exe)

if __name__ == "__main__":
    unittest.main()
