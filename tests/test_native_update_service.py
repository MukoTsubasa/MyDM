"""Live updater-service tests for native/updater_service.h.

Compiles a C++ harness (linking winhttp+bcrypt+wintrust+crypt32) plus tiny
`--self-test` stub exes with zig, then drives run_update_check() against
temp dirs and a local Python HTTP server serving a fake feed/package.
Real exes/installers are never touched: the install target is a dummy
file, and the "package" is a zip whose single MyDM.exe member is a stub
exe binary (the service now extracts the payload from the verified zip
with zip_extract.h's native inflate decoder before backup/rename; a
raw non-ZIP package must fail with extract_failed before any backup).
Nothing is wired into native/main.cpp by this header or these tests.

Scenarios: local-file feed happy path to staged+verified+backed_up with
install refused while the app-exited fact is false; hash mismatch;
placeholder signature (via wintrust mapping facts and the service
signature seam); health-db missing -> rollback plan produced+executed;
plus HTTP-feed, full install+health, VACUUM-callback backup, real
WinVerifyTrust-on-unsigned, plan-refused-zero-side-effects, and
non-ZIP / payload-missing extraction rejection checks.
"""

import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]

HARNESS = r"""
#include "updater_service.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace updater_service;
using namespace update_parity;

std::wstring g_root;
std::string g_server_base;
std::wstring g_last_db_sql_path;

struct SigCtx { std::string publisher; };
SigCtx g_sig{"ACME Code Signing Inc"};
bool sig_cb(void* ctx, const std::wstring&, AuthenticodeFacts& facts) {
    auto* c = static_cast<SigCtx*>(ctx);
    facts.checked = true;
    facts.chain_trusted = true;
    facts.publisher = c->publisher;
    facts.publisher_matches_expected =
        lower_ascii(trim(c->publisher)) ==
        lower_ascii(trim(facts.expected_publisher));
    return true;
}
struct DbCtx { std::wstring db_path; std::string last_sql; };
DbCtx g_db;
bool db_exec_cb(void* ctx, const std::string& sql) {
    auto* c = static_cast<DbCtx*>(ctx);
    c->last_sql = sql;
    size_t open = sql.find('\'');
    if (open == std::string::npos) return false;
    std::string path;
    for (size_t i = open + 1; i < sql.size(); ++i) {
        if (sql[i] == '\'') {
            if (i + 1 < sql.size() && sql[i + 1] == '\'') { path.push_back('\''); ++i; continue; }
            break;
        }
        path.push_back(sql[i]);
    }
    std::wstring dest = utf8_to_wide(path);
    g_last_db_sql_path = dest;
    return CopyFileW(c->db_path.c_str(), dest.c_str(), FALSE) != 0;
}
bool exists_w(const std::wstring& p) {
    return GetFileAttributesW(p.c_str()) != INVALID_FILE_ATTRIBUTES;
}
std::wstring root_rel(const wchar_t* rel) { return g_root + L"\\" + rel; }

UpdateServiceConfig make_config(const std::string& feed_location,
                                bool app_exited) {
    UpdateServiceConfig cfg;
    cfg.configured_feed = feed_location;
    cfg.expected.current_version = "1.0.2";
    cfg.expected.channel = "beta";
    cfg.expected.architecture = "x64";
    cfg.expected.signature_required = true;
    cfg.expected.trusted_key_id = "release-2026";
    cfg.current_exe_path = root_rel(L"current\\MyDM.exe");
    cfg.current_db_path = root_rel(L"current\\state.sqlite3");
    cfg.staging_dir = root_rel(L"staging");
    cfg.backup_dir = root_rel(L"backups");
    cfg.health_db_path = root_rel(L"health.sqlite3");
    cfg.expected_publisher = "ACME Code Signing Inc";
    cfg.publisher_matches_expected = true;
    cfg.current_exe_known_good = true;
    cfg.current_db_known_good = true;
    cfg.install_dir_writable_checked = true;
    cfg.install_dir_writable = true;
    cfg.running_exe_path = wide_to_utf8(cfg.current_exe_path);
    cfg.app_exited = app_exited;
    cfg.signature_callback = &sig_cb;
    cfg.signature_ctx = &g_sig;
    cfg.db_file_copy_when_closed = true;
    cfg.allow_insecure_localhost_http = true;
    cfg.localhost_http_base = g_server_base;
    cfg.health_timeout_ms = 5000;
    cfg.http_timeout_ms = 5000;
    g_db.db_path = cfg.current_db_path;
    return cfg;
}
std::string local_feed() { return wide_to_utf8(root_rel(L"feed.json")); }
void print_result(const ServiceResult& r) {
    std::cout << "stage=" << int(r.stage) << " reason="
              << updater_service::to_string(r.reason)
              << " detail=" << r.detail
              << " http=" << r.http_status
              << " sig=" << int(r.signature_verification)
              << " wintrust_reason=" << int(r.wintrust.reason)
              << " rollback_produced=" << r.rollback_plan_produced
              << " rolled_back=" << r.rolled_back
              << " installed=" << r.installed
              << " extracted=" << r.extracted
              << " extract_reason=" << zip_extract::to_string(r.extract_reason)
              << " stub_seam=" << r.nonzip_stub_used_for_tests
              << " win32=" << r.win32_error << std::endl;
}

void expect_backed_up(const ServiceResult& r) {
    assert(r.stage == Stage::backed_up);
    assert(r.reason == ServiceReason::app_not_exited);
    assert(r.plan.allowed && r.staged_exists);
    assert(!r.staged_sha256.empty());
    assert(r.signature_verification == SignatureVerification::verified);
    assert(exists_w(r.staged_path));
    assert(exists_w(r.backup_exe_path));
    assert(exists_w(r.backup_db_path));
    assert(r.health_db_path == root_rel(L"health.sqlite3"));
    assert(validate_backup_identity(r.backup, "1.0.2").valid);
}
void local_happy_noexit() {
    ServiceResult r = run_update_check(make_config(local_feed(), false));
    print_result(r);
    expect_backed_up(r);
}
void http_feed_noexit() {
    ServiceResult r = run_update_check(
        make_config(g_server_base + "/feed.json", false));
    print_result(r);
    expect_backed_up(r);
}
void install_health_ok() {
    ServiceResult r = run_update_check(make_config(local_feed(), true));
    print_result(r);
    assert(r.stage == Stage::completed &&
           r.reason == ServiceReason::completed);
    assert(r.installed && r.health_checked && r.health_decision.complete);
    assert(exists_w(r.health_db_path));
}
void hash_mismatch() {
    ServiceResult r = run_update_check(make_config(local_feed(), true));
    print_result(r);
    assert(r.stage == Stage::failed);
    assert(r.reason == ServiceReason::hash_mismatch);
    assert(r.backup_exe_path.empty() && r.backup_db_path.empty());
    assert(!r.staged_path.empty() && !exists_w(r.staged_path));
}
void placeholder_signature() {
    // Pure mapping fact first: placeholder publisher never verifies.
    AuthenticodeFacts f;
    f.checked = true; f.chain_trusted = true;
    f.publisher = "TODO";
    f.expected_publisher = "ACME Code Signing Inc";
    f.measured_file_sha256 = std::string(64, 'a');
    f.manifest_sha256 = std::string(64, 'a');
    WinTrustVerdict v = wintrust_verdict(f);
    assert(v.verdict == SignatureVerification::placeholder_key);
    assert(v.reason == WinTrustReject::placeholder_publisher);
    // Service path: signature seam reports a placeholder publisher.
    g_sig.publisher = "placeholder";
    ServiceResult r = run_update_check(make_config(local_feed(), true));
    print_result(r);
    assert(r.stage == Stage::failed);
    assert(r.reason == ServiceReason::signature_rejected);
    assert(r.wintrust.verdict == SignatureVerification::placeholder_key);
    assert(r.backup_exe_path.empty());
    assert(!exists_w(r.staged_path));
}
void real_wintrust_unsigned() {
    std::wstring exe = root_rel(L"current\\MyDM.exe");
    std::string hash; std::int64_t size = 0;
    assert(sha256_file(exe, hash, size));
    AuthenticodeFacts f = verify_authenticode_file(
        exe, hash, hash, "ACME Code Signing Inc", true);
    WinTrustVerdict v = wintrust_verdict(f);
    std::cout << "real_wintrust chain=" << f.chain_trusted
              << " verdict=" << int(v.verdict)
              << " reason=" << int(v.reason) << "\n";
    assert(f.checked);
    assert(!f.chain_trusted); // dummy unsigned bytes
    assert(v.verdict != SignatureVerification::verified);
}
void plan_refused_downgrade() {
    std::string feed = wide_to_utf8(root_rel(L"feed_downgrade.json"));
    ServiceResult r = run_update_check(make_config(feed, true));
    print_result(r);
    assert(r.stage == Stage::idle);
    assert(r.reason == ServiceReason::feed_rejected);
    assert(!r.plan_evaluated); // refused before any side effect
    assert(r.feed.manifest_reason == RejectReason::downgrade);
}
void vacuum_callback() {
    UpdateServiceConfig cfg = make_config(local_feed(), false);
    cfg.db_exec_callback = &db_exec_cb;
    cfg.db_exec_ctx = &g_db;
    cfg.db_file_copy_when_closed = false;
    ServiceResult r = run_update_check(cfg);
    print_result(r);
    expect_backed_up(r);
    assert(g_db.last_sql.rfind("VACUUM INTO '", 0) == 0);
    assert(!g_last_db_sql_path.empty());
}

int main(int argc, char** argv) {
    if (argc != 4) return 2;
    std::string name(argv[1]);
    g_root = utf8_to_wide(std::string(argv[2]));
    g_server_base = argv[3];
    if (name == "local_happy_noexit") local_happy_noexit();
    else if (name.rfind("beta_", 0) == 0) {
        bool remote = name == "beta_remote";
        auto cfg = make_config(remote ? g_server_base + "/feed.json" : local_feed(), true);
        cfg.expected.signature_required = name == "beta_require_signature";
        cfg.expected.trusted_key_id.clear();
        cfg.expected_publisher.clear();
        cfg.signature_callback = nullptr;
        cfg.publisher_matches_expected = false;
        cfg.allow_insecure_localhost_http = remote;
        cfg.localhost_http_base.clear();
        auto r = run_update_check(cfg);
        print_result(r);
        if (name == "beta_install") {
            assert(r.reason == ServiceReason::completed && r.installed && r.plan.local_beta);
            assert(r.signature_verification == SignatureVerification::not_checked);
        } else if (name == "beta_bad_hash") {
            assert(r.reason == ServiceReason::hash_mismatch);
        } else {
            assert(r.reason == ServiceReason::feed_rejected);
        }
    }
    else if (name == "http_feed_noexit") http_feed_noexit();
    else if (name == "install_health_ok") install_health_ok();
    else if (name == "health_missing_rollback") {
        ServiceResult r = run_update_check(make_config(local_feed(), true));
        print_result(r);
        assert(r.health_checked && r.health_decision.rollback_required);
        assert(r.health.self_test_passed && !r.health.db_opens);
        assert(r.rollback_plan_produced && r.rollback_plan.allowed);
        assert(r.rollback_plan.steps.size() == 4);
        assert(r.stage == Stage::rolled_back && r.rolled_back);
        assert(!r.installed);
    }
    else if (name == "extract_rejected") {
        // Extraction (non-ZIP package, or zip without the payload exe)
        // must fail BEFORE backups: no backup paths, staged deleted.
        ServiceResult r = run_update_check(make_config(local_feed(), true));
        print_result(r);
        assert(r.stage == Stage::failed);
        assert(r.reason == ServiceReason::extract_failed);
        assert(!r.extracted && !r.nonzip_stub_used_for_tests);
        assert(r.backup_exe_path.empty() && r.backup_db_path.empty());
        assert(!r.staged_path.empty() && !exists_w(r.staged_path));
        assert(!r.extracted_payload_path.empty() &&
               !exists_w(r.extracted_payload_path));
    }
    else if (name == "hash_mismatch") hash_mismatch();
    else if (name == "placeholder_signature") placeholder_signature();
    else if (name == "real_wintrust_unsigned") real_wintrust_unsigned();
    else if (name == "plan_refused_downgrade") plan_refused_downgrade();
    else if (name == "vacuum_callback") vacuum_callback();
    else return 2;
    std::cout << "ok\n";
    return 0;
}
"""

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
STUB_BAD = r"""
int main(int argc, char** argv) { (void)argc; (void)argv; return 0; }
"""

OLD_EXE = b"OLD-EXE-MYDM-1.0.2-" + b"x" * 2048
FAKE_DB = b"FAKE-SQLITE-DB-CONTENT-" + b"y" * 512


def zip_wrap(payload_bytes, entry_name="MyDM.exe"):
    """Wire package: a DEFLATED zip carrying the stub exe as payload."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, payload_bytes)
    return buf.getvalue()


def feed_dict(package_bytes, **overrides):
    feed = {
        "schema": 1,
        "version": "1.1.0",
        "min_version": "1.0.0",
        "channel": "beta",
        "architecture": "x64",
        "package": "MyDM-1.1.0.zip",
        "download_url": "https://updates.example.com/MyDM-1.1.0.zip",
        "sha256": hashlib.sha256(package_bytes).hexdigest(),
        "size": len(package_bytes),
        "signature": "sig-bytes-0123456789",
        "signature_key_id": "release-2026",
    }
    feed.update(overrides)
    return feed


@unittest.skipUnless(shutil.which("zig") and os.name == "nt",
                     "zig C++ compiler + Windows are required")
class NativeUpdateServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-update-svc-")
        cls.addClassCleanup(cls.temp.cleanup)
        base = pathlib.Path(cls.temp.name)
        harness_src = base / "harness.cpp"
        cls.exe = base / "harness.exe"
        harness_src.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I", str(ROOT / "native"),
             str(harness_src), "-o", str(cls.exe),
             "-lwinhttp", "-lbcrypt", "-lwintrust", "-lcrypt32"],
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
            stubs[name] = exe
        cls.stub_good = stubs["good"].read_bytes()
        cls.stub_bad = stubs["bad"].read_bytes()

    def run_scenario(self, scenario, package_bytes, feed_overrides=None,
                     downgrade_feed=False, wrap=True,
                     entry_name="MyDM.exe"):
        # `package_bytes` is the payload; by default it travels zip-wrapped
        # (production shape). wrap=False sends it raw (non-ZIP rejection).
        wire = zip_wrap(package_bytes, entry_name) if wrap else package_bytes
        with tempfile.TemporaryDirectory(prefix="mydm-svc-case-") as td:
            root = pathlib.Path(td)
            (root / "current").mkdir()
            (root / "server").mkdir()
            (root / "staging").mkdir()
            (root / "backups").mkdir()
            (root / "current" / "MyDM.exe").write_bytes(OLD_EXE)
            (root / "current" / "state.sqlite3").write_bytes(FAKE_DB)
            (root / "server" / "MyDM-1.1.0.zip").write_bytes(wire)
            feed = feed_dict(wire, **(feed_overrides or {}))
            if scenario.startswith("beta_"):
                for key in ("signature", "signature_key_id", "download_url"):
                    feed.pop(key)
                feed["package"] = (feed_overrides or {}).get("package", "MyDMNative-1.1.0.zip")
                (root / "MyDMNative-1.1.0.zip").write_bytes(wire)
                if scenario == "beta_remote":
                    feed["local_beta"] = True  # a network response cannot confer local trust
            feed_text = json.dumps(feed)
            (root / "feed.json").write_text(feed_text, encoding="utf-8")
            (root / "server" / "feed.json").write_text(
                feed_text, encoding="utf-8")
            if downgrade_feed:
                down = dict(feed, version="1.0.1")
                (root / "feed_downgrade.json").write_text(
                    json.dumps(down), encoding="utf-8")
            class QuietHandler(SimpleHTTPRequestHandler):
                def log_message(self, *_args):
                    pass

            handler = partial(QuietHandler,
                              directory=str(root / "server"))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever,
                                      daemon=True)
            thread.start()
            try:
                base_url = f"http://127.0.0.1:{server.server_port}"
                result = subprocess.run(
                    [str(self.exe), scenario, str(root), base_url],
                    capture_output=True, text=True, timeout=60, check=False)
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(result.returncode, 0,
                             result.stdout + result.stderr)
            self.assertIn("ok", result.stdout)
            self.assertTrue("stage=" in result.stdout or
                            "real_wintrust" in result.stdout,
                            result.stdout)
            # Filesystem invariants (Python-side double-check).
            current_exe = (root / "current" / "MyDM.exe").read_bytes()
            current_db = (root / "current" / "state.sqlite3").read_bytes()
            backups = sorted(p.name for p in (root / "backups").iterdir())
            staged = sorted(p.name for p in (root / "staging").iterdir())
            return {
                "stdout": result.stdout, "current_exe": current_exe,
                "current_db": current_db, "backups": backups,
                "staged": staged,
                "health_db": (root / "health.sqlite3").exists(),
            }

    def test_local_feed_happy_path_backed_up_install_refused(self):
        out = self.run_scenario("local_happy_noexit", self.stub_good)
        self.assertIn("reason=app_not_exited", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)  # never renamed
        self.assertEqual(len(out["backups"]), 2)
        self.assertIn("MyDM-1.1.0.zip", out["staged"])

    def test_http_feed_happy_path_backed_up(self):
        out = self.run_scenario("http_feed_noexit", self.stub_good)
        self.assertIn("reason=app_not_exited", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)
        self.assertEqual(len(out["backups"]), 2)

    def test_native_beta_sibling_zip_requires_no_http_or_signature_stub(self):
        out = self.run_scenario("beta_install", self.stub_good)
        self.assertEqual(out["current_exe"], self.stub_good)
        self.assertEqual(len(out["backups"]), 2)
        self.assertTrue(out["health_db"])

    def test_native_beta_sibling_zip_enforces_source_integrity_and_policy(self):
        for scenario, overrides in [
            ("beta_bad_hash", {"sha256": "a" * 64}),
            ("beta_remote", {}),
            ("beta_require_signature", {}),
            ("beta_wrong_name", {"package": "MyDM-1.1.0.zip"}),
            ("beta_traversal", {"package": "../MyDMNative-1.1.0.zip"}),
        ]:
            with self.subTest(scenario):
                out = self.run_scenario(scenario, self.stub_good, overrides)
                self.assertEqual(out["current_exe"], OLD_EXE)
                self.assertEqual(out["current_db"], FAKE_DB)
                self.assertEqual(out["backups"], [])
                self.assertEqual(out["staged"], [])

    def test_hash_mismatch_refusal(self):
        wrong = hashlib.sha256(b"X" * len(self.stub_good)).hexdigest()
        out = self.run_scenario("hash_mismatch", self.stub_good,
                                {"sha256": wrong})
        self.assertIn("reason=hash_mismatch", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)
        self.assertEqual(out["backups"], [])
        self.assertEqual(out["staged"], [])

    def test_nonzip_package_rejected_before_backup(self):
        # Raw stub exe as the staged "package": correct size/hash vs the
        # manifest, yet extraction must fail (not a zip) with no backup
        # or payload left behind and the live exe untouched.
        out = self.run_scenario("extract_rejected", self.stub_good,
                                wrap=False)
        self.assertIn("reason=extract_failed", out["stdout"])
        self.assertIn("extracted=0", out["stdout"])
        self.assertIn("stub_seam=0", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)
        self.assertEqual(out["backups"], [])
        self.assertEqual(out["staged"], [])

    def test_zip_without_payload_exe_rejected_before_backup(self):
        out = self.run_scenario("extract_rejected", self.stub_good,
                                entry_name="readme.txt")
        self.assertIn("reason=extract_failed", out["stdout"])
        self.assertIn("extract_failed:payload_not_found", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)
        self.assertEqual(out["backups"], [])
        self.assertEqual(out["staged"], [])

    def test_placeholder_signature_refusal(self):
        out = self.run_scenario("placeholder_signature", self.stub_good)
        self.assertIn("reason=signature_rejected", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)
        self.assertEqual(out["backups"], [])

    def test_real_wintrust_unsigned_fails_closed(self):
        out = self.run_scenario("real_wintrust_unsigned", self.stub_good)
        self.assertIn("chain=0", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)

    def test_health_missing_rollback_plan_and_restore(self):
        out = self.run_scenario("health_missing_rollback", self.stub_bad)
        self.assertIn("rollback_produced=1", out["stdout"])
        self.assertIn("rolled_back=1", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)  # restored
        self.assertEqual(out["current_db"], FAKE_DB)    # restored
        self.assertFalse(out["health_db"])

    def test_install_and_health_ok_completes(self):
        out = self.run_scenario("install_health_ok", self.stub_good)
        self.assertIn("reason=completed", out["stdout"])
        self.assertEqual(out["current_exe"], self.stub_good)
        self.assertTrue(out["health_db"])

    def test_plan_refused_zero_side_effects(self):
        out = self.run_scenario("plan_refused_downgrade", self.stub_good,
                                downgrade_feed=True)
        self.assertIn("reason=feed_rejected", out["stdout"])
        self.assertEqual(out["current_exe"], OLD_EXE)
        self.assertEqual(out["backups"], [])
        self.assertEqual(out["staged"], [])

    def test_vacuum_into_callback_backup(self):
        out = self.run_scenario("vacuum_callback", self.stub_good)
        self.assertIn("reason=app_not_exited", out["stdout"])
        self.assertEqual(len(out["backups"]), 2)


if __name__ == "__main__":
    unittest.main()
