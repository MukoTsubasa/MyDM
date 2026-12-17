"""Staged execution-planning tests for native/update_parity.h.

Compiles only the header as an ordinary C++17 translation unit (no Win32, no
network, no running MyDM, no installer/host changes). The planners under
test are pure: they emit step intentions and refuse (with zero steps) on
downgrade, bad hash, placeholder signature, missing/known-bad backup,
registration switch, missing health checks, or a non-failure rollback.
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
#include <vector>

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
    e.signature_required = true;
    e.trusted_key_id = "release-2026";
    return e;
}
BackupMarkers good_backup() { // execution-grade identity: hash+size present
    BackupMarkers b;
    b.exe_present = true; b.exe_known_good = true;
    b.db_present = true; b.db_known_good = true;
    b.version = "1.0.2";
    b.exe_sha256 = std::string(64, 'c'); b.exe_size = 999;
    b.db_sha256 = std::string(64, 'd'); b.db_size = 888;
    return b;
}
StagedPlanInput good_input() {
    StagedPlanInput in;
    in.manifest = valid_manifest();
    in.expected = expected();
    in.current_version = "1.0.2";
    in.signature_verification = SignatureVerification::verified;
    in.backup = good_backup();
    in.staging_dir = "updates/1.1.0";
    return in;
}
bool has_pre(const std::vector<std::string>& v, const std::string& s) {
    for (const auto& x : v) if (x == s) return true;
    return false;
}
void staged_plan_happy() {
    StagedPlanInput in = good_input();
    in.expected.current_version = ""; // explicit current_version must win
    StagedPlan p = build_staged_plan(in);
    assert(p.allowed && p.reason == PlanRejectReason::none);
    assert(p.current_version == "1.0.2" && p.candidate_version == "1.1.0");
    assert(p.package_sha256 == std::string(64, 'a'));
    assert(p.staging_path == "updates/1.1.0/MyDM-1.1.0.zip");
    assert(p.backup_exe_filename == "MyDM-backup-1.0.2-aaaaaaaa.exe");
    assert(p.backup_db_filename ==
           "MyDM-backup-1.0.2-aaaaaaaa.sqlite3.bak");
    std::vector<PlanStepKind> kinds = {
        PlanStepKind::download_to_staging, PlanStepKind::verify_size,
        PlanStepKind::verify_hash, PlanStepKind::verify_signature,
        PlanStepKind::stage_verified_package, PlanStepKind::backup_current_exe,
        PlanStepKind::backup_current_db, PlanStepKind::install_by_rename,
        PlanStepKind::require_health_check};
    std::vector<Stage> stages = {
        Stage::manifest_validated, Stage::downloaded, Stage::downloaded,
        Stage::downloaded, Stage::verified, Stage::staged, Stage::staged,
        Stage::backed_up, Stage::health_check_pending};
    assert(p.steps.size() == kinds.size());
    for (size_t i = 0; i < kinds.size(); ++i) {
        assert(p.steps[i].kind == kinds[i]);
        assert(p.steps[i].stage == stages[i]); // required stage-before
        assert(!p.steps[i].overwrite_running_exe);
        assert(!p.steps[i].switches_registration);
        assert(!p.steps[i].preconditions.empty());
    }
    assert(p.steps[0].target == p.staging_path);
    assert(has_pre(p.steps[0].preconditions, "https_download_url"));
    assert(p.steps[0].completion_event == StageEvent::download_complete);
    assert(p.steps[3].completion_event == StageEvent::verification_passed);
    assert(has_pre(p.steps[3].preconditions, "signature_not_placeholder"));
    assert(p.steps[4].completion_event == StageEvent::staging_copied);
    assert(p.steps[5].target == p.backup_exe_filename);
    assert(p.steps[6].target == p.backup_db_filename);
    assert(p.steps[6].completion_event == StageEvent::backup_created);
    assert(p.steps[7].target == p.staging_path); // rename source, not target
    assert(has_pre(p.steps[7].preconditions,
                   "rename_not_overwrite_running_exe"));
    assert(has_pre(p.steps[7].preconditions, "no_registration_switch"));
    assert(p.steps[7].completion_event == StageEvent::install_succeeded);
    assert(p.steps[8].target == "1.1.0");
    assert(has_pre(p.steps[8].preconditions, "db_open_checked_and_opens"));
    // Bare staging dir yields the bare package basename as target.
    StagedPlanInput bare = good_input(); bare.staging_dir = "";
    assert(build_staged_plan(bare).staging_path == "MyDM-1.1.0.zip");
}
void staged_plan_refusals() {
    auto refused = [](const StagedPlan& p) {
        assert(!p.allowed && p.steps.empty());
    };
    StagedPlanInput in;
    in = good_input(); in.manifest.version = "1.0.1";
    StagedPlan p = build_staged_plan(in); refused(p);
    assert(p.reason == PlanRejectReason::manifest_rejected &&
           p.manifest_reason == RejectReason::downgrade);
    in = good_input(); in.manifest.sha256 = std::string(64, 'g');
    p = build_staged_plan(in); refused(p);
    assert(p.manifest_reason == RejectReason::invalid_sha256);
    in = good_input(); in.manifest.signature_key_id = "TODO";
    p = build_staged_plan(in); refused(p);
    assert(p.manifest_reason == RejectReason::signature_placeholder_key);
    in = good_input();
    in.signature_verification = SignatureVerification::placeholder_key;
    p = build_staged_plan(in); refused(p);
    assert(p.manifest_reason == RejectReason::signature_placeholder_key);
    in = good_input(); in.backup = BackupMarkers{}; // no backup at all
    p = build_staged_plan(in); refused(p);
    assert(p.reason == PlanRejectReason::backup_identity_invalid &&
           p.backup_reason == BackupIdentityReject::missing_backup_exe);
    in = good_input(); in.backup.version = "1.0.1"; // known-bad: wrong build
    p = build_staged_plan(in); refused(p);
    assert(p.backup_reason == BackupIdentityReject::backup_version_mismatch);
    in = good_input(); in.backup.exe_size = 0; // legacy marker, no size fact
    p = build_staged_plan(in); refused(p);
    assert(p.backup_reason == BackupIdentityReject::missing_exe_size);
    in = good_input(); in.switches_extension_or_host_registration = true;
    p = build_staged_plan(in); refused(p);
    assert(p.reason == PlanRejectReason::install_rejected &&
           p.install_reason ==
               InstallRejectReason::forbidden_registration_switch);
    in = good_input(); in.would_overwrite_running_exe = true;
    p = build_staged_plan(in); refused(p);
    assert(p.install_reason ==
           InstallRejectReason::would_overwrite_running_exe);
}
void backup_naming_and_identity() {
    std::string h(64, 'a');
    assert(backup_exe_name("1.0.2", h) == "MyDM-backup-1.0.2-aaaaaaaa.exe");
    assert(backup_exe_name("1.0.2", h) == backup_exe_name("1.0.2", h)); // stable
    assert(backup_exe_name("1.0.2", std::string(64, 'A')) ==
           backup_exe_name("1.0.2", h)); // case-insensitive hash
    assert(backup_exe_name("1.0.3", h) != backup_exe_name("1.0.2", h));
    assert(backup_exe_name("1.0.2", std::string(64, 'b')) !=
           backup_exe_name("1.0.2", h));
    assert(backup_db_name("1.0.2", h) ==
           "MyDM-backup-1.0.2-aaaaaaaa.sqlite3.bak");
    assert(backup_exe_name("junk", h).empty());
    assert(backup_exe_name("1.0.2", "not-a-hash").empty());
    assert(backup_db_name("", h).empty());
    assert(hash_prefix(h) == "aaaaaaaa");
    assert(hash_prefix("bad").empty());
    // Identity: version must equal expected previous; hash+size required.
    assert(validate_backup_identity(good_backup(), "1.0.2").valid);
    assert(validate_backup_identity(good_backup(), "1.0.2.0").valid); // equality
    BackupMarkers b;
    b = good_backup(); b.version = "1.0.1";
    assert(validate_backup_identity(b, "1.0.2").reason ==
           BackupIdentityReject::backup_version_mismatch);
    b = good_backup(); b.version = "junk";
    assert(validate_backup_identity(b, "1.0.2").reason ==
           BackupIdentityReject::invalid_backup_version);
    b = good_backup(); b.exe_sha256 = "";
    assert(validate_backup_identity(b, "1.0.2").reason ==
           BackupIdentityReject::missing_or_invalid_exe_hash);
    b = good_backup(); b.db_sha256 = "xyz";
    assert(validate_backup_identity(b, "1.0.2").reason ==
           BackupIdentityReject::missing_or_invalid_db_hash);
    b = good_backup(); b.db_size = 0;
    assert(validate_backup_identity(b, "1.0.2").reason ==
           BackupIdentityReject::missing_db_size);
    b = good_backup(); b.db_known_good = false;
    assert(validate_backup_identity(b, "1.0.2").reason ==
           BackupIdentityReject::db_backup_not_known_good);
}
RollbackPlanInput good_rollback_input(const StagedPlan& p) {
    RollbackPlanInput in;
    in.stage = Stage::failed;
    in.health_failed = true;
    in.backup = good_backup();
    in.expected_previous_version = "1.0.2";
    in.attempted_version = "1.1.0";
    in.package_sha256 = p.package_sha256; // same hash the plan named backups with
    in.staged_candidate_path = p.staging_path;
    return in;
}
void rollback_plan() {
    StagedPlan plan = build_staged_plan(good_input());
    assert(plan.allowed);
    RollbackPlan r = build_rollback_plan(good_rollback_input(plan));
    assert(r.allowed && r.reason == PlanRejectReason::none);
    // Restore targets must be exactly the filenames the staged plan chose.
    assert(r.backup_exe_filename == plan.backup_exe_filename);
    assert(r.backup_db_filename == plan.backup_db_filename);
    std::vector<RollbackStepKind> kinds = {
        RollbackStepKind::restore_backup_exe, RollbackStepKind::restore_backup_db,
        RollbackStepKind::clear_staged_candidate,
        RollbackStepKind::mark_rolled_back};
    std::vector<Stage> stages = {Stage::failed, Stage::rolling_back,
                                 Stage::rolling_back, Stage::rolling_back};
    assert(r.steps.size() == kinds.size());
    for (size_t i = 0; i < kinds.size(); ++i) {
        assert(r.steps[i].kind == kinds[i]);
        assert(r.steps[i].stage == stages[i]);
        assert(!r.steps[i].overwrite_running_exe);
        assert(!r.steps[i].switches_registration);
    }
    assert(r.steps[0].target == plan.backup_exe_filename);
    assert(r.steps[0].completion_event == StageEvent::rollback_started);
    assert(has_pre(r.steps[0].preconditions, "no_registration_switch"));
    assert(r.steps[1].target == plan.backup_db_filename);
    assert(r.steps[2].target == plan.staging_path);
    assert(r.steps[3].target == "1.1.0");
    assert(r.steps[3].completion_event == StageEvent::rollback_succeeded);
}
void rollback_plan_refusals() {
    StagedPlan plan = build_staged_plan(good_input());
    auto refused = [](const RollbackPlan& r) {
        assert(!r.allowed && r.steps.empty());
    };
    RollbackPlanInput in;
    in = good_rollback_input(plan); in.stage = Stage::health_check_pending;
    RollbackPlan r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::wrong_stage);
    in = good_rollback_input(plan); in.stage = Stage::completed;
    r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::wrong_stage);
    in = good_rollback_input(plan);
    in.health_failed = false; in.install_failed = false; // failed, but no cause
    r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::rollback_not_eligible &&
           r.rollback_reason == RollbackRejectReason::no_failure);
    in = good_rollback_input(plan); in.backup.db_present = false;
    r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::backup_identity_invalid &&
           r.backup_reason == BackupIdentityReject::missing_db_backup);
    in = good_rollback_input(plan); in.backup.version = "1.0.1";
    r = build_rollback_plan(in); refused(r);
    assert(r.backup_reason == BackupIdentityReject::backup_version_mismatch);
    in = good_rollback_input(plan); in.backup.exe_sha256 = "";
    r = build_rollback_plan(in); refused(r);
    assert(r.backup_reason ==
           BackupIdentityReject::missing_or_invalid_exe_hash);
    in = good_rollback_input(plan);
    in.switches_extension_or_host_registration = true;
    r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::rollback_not_eligible &&
           r.rollback_reason ==
               RollbackRejectReason::forbidden_registration_switch);
    in = good_rollback_input(plan); in.would_overwrite_running_exe = true;
    r = build_rollback_plan(in); refused(r);
    assert(r.rollback_reason ==
           RollbackRejectReason::would_overwrite_running_exe);
    in = good_rollback_input(plan); in.staged_candidate_path = "";
    r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::missing_staged_candidate);
    in = good_rollback_input(plan); in.package_sha256 = "bad";
    r = build_rollback_plan(in); refused(r);
    assert(r.reason == PlanRejectReason::invalid_package_hash);
    // Install-failed (not health) is the other legitimate trigger.
    in = good_rollback_input(plan);
    in.health_failed = false; in.install_failed = true;
    assert(build_rollback_plan(in).allowed);
}
HealthCheckFacts passing_facts() {
    HealthCheckFacts f;
    f.exe_launch_checked = true; f.exe_launched = true;
    f.self_test_checked = true; f.self_test_passed = true;
    f.db_open_checked = true; f.db_opens = true;
    return f;
}
void health_check() {
    HealthDecision d = health_check_decision(passing_facts());
    assert(d.complete && !d.rollback_required &&
           d.reason == HealthRejectReason::none);
    assert(d.next_event() == StageEvent::health_passed);
    assert(health_check_event(d) == StageEvent::health_passed);
    // Missing checks fail closed to rollback, one reason per missing axis.
    HealthDecision none = health_check_decision(HealthCheckFacts{});
    assert(!none.complete && none.rollback_required &&
           none.reason == HealthRejectReason::missing_exe_launch_check);
    assert(none.next_event() == StageEvent::health_failed);
    HealthCheckFacts f = passing_facts(); f.self_test_checked = false;
    d = health_check_decision(f);
    assert(d.rollback_required && d.reason ==
           HealthRejectReason::missing_self_test_check);
    f = passing_facts(); f.db_open_checked = false;
    d = health_check_decision(f);
    assert(d.rollback_required && d.reason ==
           HealthRejectReason::missing_db_open_check);
    // Checked-but-failed also rolls back, with the failing axis named.
    f = passing_facts(); f.exe_launched = false;
    d = health_check_decision(f);
    assert(d.rollback_required && d.reason ==
           HealthRejectReason::exe_launch_failed);
    f = passing_facts(); f.self_test_passed = false;
    d = health_check_decision(f);
    assert(d.rollback_required && d.reason ==
           HealthRejectReason::self_test_failed);
    f = passing_facts(); f.db_opens = false;
    d = health_check_decision(f);
    assert(d.rollback_required && d.reason ==
           HealthRejectReason::db_open_failed);
    // Wrong stage never completes, even with passing facts.
    d = health_check_decision(passing_facts(), Stage::completed);
    assert(d.rollback_required && d.reason == HealthRejectReason::wrong_stage);
}
int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "staged_plan") staged_plan_happy();
    else if (name == "staged_refusals") staged_plan_refusals();
    else if (name == "backup_naming") backup_naming_and_identity();
    else if (name == "rollback_plan") rollback_plan();
    else if (name == "rollback_refusals") rollback_plan_refusals();
    else if (name == "health_check") health_check();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUpdateExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-update-exec-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "exec.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "exec.exe"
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

    def test_staged_plan_happy_path_order_and_stages(self):
        self.check("staged_plan")

    def test_staged_plan_refusals(self):
        self.check("staged_refusals")

    def test_backup_naming_stability_and_identity(self):
        self.check("backup_naming")

    def test_rollback_plan_only_after_failure(self):
        self.check("rollback_plan")

    def test_rollback_plan_refusals(self):
        self.check("rollback_refusals")

    def test_health_check_missing_fails_closed_to_rollback(self):
        self.check("health_check")


if __name__ == "__main__":
    unittest.main()
