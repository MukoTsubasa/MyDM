"""Isolated C++ decision tests for native/update_parity.h.

Compiles only the header as an ordinary C++17 translation unit (no Win32, no
network, no running MyDM, no installer/host changes). Caller-supplied facts
(signature verdict, staged size/hash, backup markers) are fixtures only.
"""

import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "update_parity.h"
#include <cassert>
#include <iostream>
#include <string>

using namespace update_parity;

Manifest valid_manifest() {
    Manifest m;
    m.schema = 1;
    m.version = "1.1.0";
    m.min_version = "1.0.0";
    m.channel = "beta";
    m.architecture = "x64";
    m.package = "MyDM-1.1.0.zip";
    m.download_url = "https://updates.example.com/MyDM-1.1.0.zip";
    m.sha256 = std::string(64, 'a');
    m.size = 12345;
    m.has_size = true;
    m.signature = "sig-bytes-0123456789";
    m.signature_key_id = "release-2026";
    return m;
}
Expected expected() {
    Expected e;
    e.current_version = "1.0.2";
    e.channel = "beta";
    e.architecture = "x64";
    return e;
}
void versions() {
    assert(parse_version("1.0.2") && parse_version("1.0.10") &&
           parse_version("2") && parse_version("1.0.0.1"));
    assert(!parse_version(""));
    assert(!parse_version("1.a.0"));   // Python would zero this; native rejects
    assert(!parse_version("1..0"));
    assert(!parse_version("1.0."));
    assert(!parse_version("-1.0.0"));
    assert(!parse_version("1.0.0.0.0"));
    assert(!parse_version("v1.0.0"));
    assert(compare_version(*parse_version("1.0.10"), *parse_version("1.0.9")) > 0);
    assert(compare_version(*parse_version("1.0"), *parse_version("1.0.0")) == 0);
    assert(compare_version(*parse_version("0.9.9"), *parse_version("1.0.0")) < 0);
}
void manifest_accept_and_relations() {
    auto base = valid_manifest();
    auto ok = validate_manifest(base, expected(), SignatureVerification::verified);
    assert(ok.accepted() && ok.reason == RejectReason::none);
    assert(ok.normalized_sha256 == std::string(64, 'a'));
    Manifest same = base; same.version = "1.0.2";
    auto same_d = validate_manifest(same, expected());
    assert(same_d.outcome == ManifestOutcome::no_update &&
           same_d.reason == RejectReason::same_version);
    Manifest down = base; down.version = "1.0.1";
    assert(validate_manifest(down, expected()).reason == RejectReason::downgrade);
    Manifest below = base; below.min_version = "1.5.0";
    assert(validate_manifest(below, expected()).reason == RejectReason::below_minimum);
    Manifest badmin = base; badmin.min_version = "soon";
    assert(validate_manifest(badmin, expected()).reason == RejectReason::invalid_min_version);
    Manifest badcur = base; Expected e = expected(); e.current_version = "x";
    assert(validate_manifest(badcur, e).reason == RejectReason::invalid_current_version);
}
void manifest_rejects() {
    auto check = [](Manifest m, RejectReason r) {
        assert(validate_manifest(m, expected()).reason == r);
    };
    Manifest m;
    m = valid_manifest(); m.schema = 2; check(m, RejectReason::unsupported_schema);
    m = valid_manifest(); m.channel = "stable"; check(m, RejectReason::channel_mismatch);
    m = valid_manifest(); m.channel = "Beta"; check(m, RejectReason::channel_mismatch);
    m = valid_manifest(); m.channel = ""; check(m, RejectReason::channel_mismatch);
    m = valid_manifest(); m.architecture = "arm64"; check(m, RejectReason::architecture_mismatch);
    m = valid_manifest(); m.architecture = ""; check(m, RejectReason::architecture_mismatch);
    m = valid_manifest(); m.download_url = "http://updates.example.com/MyDM-1.1.0.zip";
    check(m, RejectReason::invalid_download_url);
    m = valid_manifest(); m.download_url = "https://user@updates.example.com/MyDM-1.1.0.zip";
    check(m, RejectReason::invalid_download_url);
    m = valid_manifest(); m.download_url = "";
    check(m, RejectReason::invalid_download_url);
    m = valid_manifest(); m.package = "..\\MyDM-1.1.0.zip";
    check(m, RejectReason::invalid_package_name);
    m = valid_manifest(); m.package = "MyDM-1.1.0.exe";
    check(m, RejectReason::invalid_package_name);
    m = valid_manifest(); m.download_url = "https://updates.example.com/Other.zip";
    check(m, RejectReason::invalid_package_name); // package/url basename mismatch
    m = valid_manifest(); m.sha256 = std::string(63, 'a');
    check(m, RejectReason::invalid_sha256);
    m = valid_manifest(); m.sha256 = std::string(64, 'g');
    check(m, RejectReason::invalid_sha256);
    m = valid_manifest(); m.size = 0; check(m, RejectReason::invalid_size);
    m = valid_manifest(); m.size = -5; check(m, RejectReason::invalid_size);
    m = valid_manifest(); m.has_size = false; check(m, RejectReason::invalid_size);
    m = valid_manifest(); m.version = "1.x.0"; check(m, RejectReason::invalid_version);
    m = valid_manifest(); m.sha256 = std::string(64, 'A'); // uppercase normalizes
    assert(validate_manifest(m, expected()).accepted());
}
void signature_rules() {
    Expected req = expected(); req.signature_required = true; req.trusted_key_id = "release-2026";
    Manifest m = valid_manifest();
    assert(validate_manifest(m, req, SignatureVerification::verified).accepted());
    assert(validate_manifest(m, req, SignatureVerification::not_checked).reason ==
           RejectReason::signature_not_verified);
    assert(validate_manifest(m, req, SignatureVerification::failed).reason ==
           RejectReason::signature_failed);
    assert(validate_manifest(m, req, SignatureVerification::placeholder_key).reason ==
           RejectReason::signature_placeholder_key);
    Manifest ph = valid_manifest(); ph.signature_key_id = "TODO";
    assert(validate_manifest(ph, req, SignatureVerification::verified).reason ==
           RejectReason::signature_placeholder_key);
    Manifest none = valid_manifest(); none.signature = ""; none.signature_key_id = "";
    assert(validate_manifest(none, req, SignatureVerification::verified).reason ==
           RejectReason::signature_placeholder_key); // placeholder checked before missing
    Manifest wrongkey = valid_manifest(); wrongkey.signature_key_id = "other-key-1";
    assert(validate_manifest(wrongkey, req, SignatureVerification::verified).reason ==
           RejectReason::signature_untrusted_key);
    // Not required: still fail closed on an explicit failure verdict,
    // but an absent optional signature is acceptable for the legacy feed shape.
    assert(validate_manifest(m, expected(), SignatureVerification::failed).reason ==
           RejectReason::signature_failed);
    Manifest legacy = valid_manifest();
    legacy.signature = "real-signature-value"; legacy.signature_key_id = "release-2026";
    assert(validate_manifest(legacy, expected(), SignatureVerification::not_checked).accepted());
}
void staged_verification() {
    Manifest m = valid_manifest();
    StagedPackage s; s.exists = true; s.actual_size = m.size;
    s.actual_sha256 = std::string(64, 'A'); // case-insensitive
    assert(verify_staged(m, s, expected()).allowed);
    StagedPackage miss; miss.exists = false;
    assert(verify_staged(m, miss, expected()).reason == RejectReason::missing_package);
    StagedPackage small = s; small.actual_size = m.size - 1;
    assert(verify_staged(m, small, expected()).reason == RejectReason::size_mismatch);
    StagedPackage badhash = s; badhash.actual_sha256 = std::string(64, 'b');
    assert(verify_staged(m, badhash, expected()).reason == RejectReason::hash_mismatch);
    StagedPackage badfmt = s; badfmt.actual_sha256 = "xyz";
    assert(verify_staged(m, badfmt, expected()).reason == RejectReason::invalid_sha256);
    Expected req = expected(); req.signature_required = true;
    assert(verify_staged(m, s, req).reason == RejectReason::signature_not_verified);
    s.signature = SignatureVerification::verified;
    assert(verify_staged(m, s, req).allowed);
}
void json_parse() {
    Manifest m;
    std::string good = "{\"schema\":1,\"version\":\"1.1.0\",\"min_version\":\"1.0.0\","
        "\"channel\":\"beta\",\"architecture\":\"x64\","
        "\"package\":\"MyDM-1.1.0.zip\","
        "\"download_url\":\"https://updates.example.com/MyDM-1.1.0.zip\","
        "\"sha256\":\"" + std::string(64, 'a') + "\",\"size\":12345,"
        "\"signature\":\"sig-bytes-0123456789\",\"signature_key_id\":\"release-2026\"}";
    assert(manifest_from_json_text(good, m));
    auto d = validate_manifest(m, expected(), SignatureVerification::verified);
    assert(d.accepted());
    Manifest bad;
    assert(!manifest_from_json_text("{\"schema\":\"1\"}", bad)); // wrong type, no coercion
    assert(!manifest_from_json_text("[1,2]", bad));
    assert(!manifest_from_json_text("{bad", bad));
    assert(!manifest_from_json_text("{\"schema\":1,\"size\":1.5}", bad));
}
void state_machine() {
    using S = Stage; using E = StageEvent;
    assert(next_stage(S::idle, E::manifest_accepted) == S::manifest_validated);
    assert(next_stage(S::manifest_validated, E::download_started) == S::downloading);
    assert(next_stage(S::downloading, E::download_complete) == S::downloaded);
    assert(next_stage(S::downloaded, E::verification_passed) == S::verified);
    assert(next_stage(S::downloaded, E::verification_failed) == S::failed);
    assert(next_stage(S::verified, E::staging_copied) == S::staged);
    assert(next_stage(S::staged, E::backup_created) == S::backed_up);
    assert(next_stage(S::backed_up, E::install_started) == S::installing);
    assert(next_stage(S::installing, E::install_succeeded) == S::health_check_pending);
    assert(next_stage(S::health_check_pending, E::health_passed) == S::completed);
    assert(next_stage(S::health_check_pending, E::health_failed) == S::failed);
    assert(next_stage(S::failed, E::rollback_started) == S::rolling_back);
    assert(next_stage(S::rolling_back, E::rollback_succeeded) == S::rolled_back);
    assert(next_stage(S::rolling_back, E::rollback_failed) == S::rollback_failed);
    assert(next_stage(S::completed, E::reset) == S::idle);
    // Illegal shortcuts never transition.
    assert(!next_stage(S::idle, E::install_started));
    assert(!next_stage(S::verified, E::install_started));
    assert(!next_stage(S::staged, E::install_started));
    assert(!next_stage(S::downloading, E::verification_passed));
    assert(!next_stage(S::installing, E::health_passed));
    assert(!next_stage(S::completed, E::rollback_started));
    assert(is_terminal_stage(S::completed) && is_terminal_stage(S::rolled_back));
    assert(is_failure_stage(S::failed));
}
BackupMarkers good_backup() {
    BackupMarkers b;
    b.exe_present = true; b.exe_known_good = true;
    b.db_present = true; b.db_known_good = true;
    b.version = "1.0.2"; b.exe_sha256 = std::string(64, 'c');
    return b;
}
InstallContext good_install() {
    InstallContext c;
    c.stage = Stage::backed_up;
    c.manifest_verified = true; c.staged_verified = true;
    c.backup = good_backup();
    c.current_version = "1.0.2"; c.candidate_version = "1.1.0";
    return c;
}
void install_gate() {
    assert(install_decision(good_install()).allowed);
    InstallContext c;
    c = good_install(); c.stage = Stage::staged;
    assert(install_decision(c).reason == InstallRejectReason::wrong_stage);
    c = good_install(); c.staged_verified = false;
    assert(install_decision(c).reason == InstallRejectReason::staged_not_verified);
    c = good_install(); c.manifest_verified = false;
    assert(install_decision(c).reason == InstallRejectReason::manifest_not_verified);
    c = good_install(); c.backup.exe_present = false;
    assert(install_decision(c).reason == InstallRejectReason::missing_backup_exe);
    c = good_install(); c.backup.exe_known_good = false;
    assert(install_decision(c).reason == InstallRejectReason::backup_exe_not_known_good);
    c = good_install(); c.backup.db_present = false;
    assert(install_decision(c).reason == InstallRejectReason::missing_db_backup);
    c = good_install(); c.backup.db_known_good = false;
    assert(install_decision(c).reason == InstallRejectReason::db_backup_not_known_good);
    c = good_install(); c.backup.version = "1.0.1";
    assert(install_decision(c).reason == InstallRejectReason::backup_version_mismatch);
    c = good_install(); c.backup.version = "junk";
    assert(install_decision(c).reason == InstallRejectReason::invalid_backup_version);
    c = good_install(); c.candidate_version = "1.0.1";
    assert(install_decision(c).reason == InstallRejectReason::downgrade);
    c = good_install(); c.candidate_version = "1.0.2";
    assert(install_decision(c).reason == InstallRejectReason::same_version);
    c = good_install(); c.would_overwrite_running_exe = true;
    assert(install_decision(c).reason == InstallRejectReason::would_overwrite_running_exe);
    c = good_install(); c.switches_extension_or_host_registration = true;
    assert(install_decision(c).reason == InstallRejectReason::forbidden_registration_switch);
}
void rollback_rules() {
    RollbackContext c;
    c.health_failed = true; c.install_failed = false;
    c.backup = good_backup();
    c.expected_previous_version = "1.0.2"; c.attempted_version = "1.1.0";
    assert(rollback_decision(c).eligible);
    RollbackContext x = c; x.health_failed = false;
    assert(rollback_decision(x).reason == RollbackRejectReason::no_failure);
    x = c; x.install_failed = true; x.health_failed = false;
    assert(rollback_decision(x).eligible);
    x = c; x.backup.db_known_good = false;
    assert(rollback_decision(x).reason == RollbackRejectReason::db_backup_not_known_good);
    x = c; x.backup.exe_known_good = false;
    assert(rollback_decision(x).reason == RollbackRejectReason::backup_exe_not_known_good);
    x = c; x.backup.exe_present = false;
    assert(rollback_decision(x).reason == RollbackRejectReason::missing_backup_exe);
    x = c; x.backup.db_present = false;
    assert(rollback_decision(x).reason == RollbackRejectReason::missing_db_backup);
    x = c; x.expected_previous_version = "1.0.1";
    assert(rollback_decision(x).reason == RollbackRejectReason::backup_version_mismatch);
    x = c; x.attempted_version = "1.0.2"; // rolling back to the attempted build itself
    assert(rollback_decision(x).reason == RollbackRejectReason::backup_version_mismatch);
    x = c; x.would_overwrite_running_exe = true;
    assert(rollback_decision(x).reason == RollbackRejectReason::would_overwrite_running_exe);
    x = c; x.switches_extension_or_host_registration = true;
    assert(rollback_decision(x).reason == RollbackRejectReason::forbidden_registration_switch);
}
int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "versions") versions();
    else if (name == "manifest_relations") manifest_accept_and_relations();
    else if (name == "manifest_rejects") manifest_rejects();
    else if (name == "signature") signature_rules();
    else if (name == "staged") staged_verification();
    else if (name == "json") json_parse();
    else if (name == "state_machine") state_machine();
    else if (name == "install_gate") install_gate();
    else if (name == "rollback") rollback_rules();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUpdateParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-update-parity-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "parity.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "parity.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-I",
             str(ROOT / "native"), str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario], capture_output=True,
            text=True, timeout=15, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_versions_strict_parse_and_compare(self):
        self.check("versions")

    def test_manifest_accept_downgrade_same_and_minimum(self):
        self.check("manifest_relations")

    def test_manifest_field_rejections(self):
        self.check("manifest_rejects")

    def test_signature_placeholder_and_required_fail_closed(self):
        self.check("signature")

    def test_staged_size_and_hash_verification(self):
        self.check("staged")

    def test_manifest_json_parse(self):
        self.check("json")

    def test_staging_state_machine(self):
        self.check("state_machine")

    def test_install_gate_requires_known_good_backups(self):
        self.check("install_gate")

    def test_rollback_eligibility(self):
        self.check("rollback")


if __name__ == "__main__":
    unittest.main()
