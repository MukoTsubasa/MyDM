"""Feed sourcing / executor-state tests for native/update_parity.h.

Compiles only the header as an ordinary C++17 translation unit (no Win32,
no network, no installer/host changes). Caller-supplied facts (fetched
feed body/status, measured size/hash, backup markers, app-exited flag,
Authenticode facts, writable-check) are fixtures only; the new pure
helpers classify them and gate executor advances.

Python references mirrored:
  * app/updater.py:27-33 default_feed_path (config "update_feed" else
    LATEST_PATH), :83-87 check(), :151-195 launch() detached --pid wait
    plus ShellExecuteEx "runas" elevation;
  * app/version.py:15 APP_VERSION, :19-20 LOCALAPPDATA fallback, :32-33
    LATEST_PATH = <LOCAL_DATA>/MyDM/releases/latest.json.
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
std::string good_feed_json(const std::string& version) {
    return "{\"schema\":1,\"version\":\"" + version + "\",\"min_version\":\"1.0.0\","
        "\"channel\":\"beta\",\"architecture\":\"x64\","
        "\"package\":\"MyDM-1.1.0.zip\","
        "\"download_url\":\"https://updates.example.com/MyDM-1.1.0.zip\","
        "\"sha256\":\"" + std::string(64, 'a') + "\",\"size\":12345,"
        "\"signature\":\"sig-bytes-0123456789\",\"signature_key_id\":\"release-2026\"}";
}
bool has_token(const std::vector<std::string>& v, const std::string& s) {
    for (const auto& x : v) if (x == s) return true;
    return false;
}

void feed_resolution() {
    // Configured https feed wins (app/updater.py:30-32, stripped).
    FeedSourceInput in;
    in.local_app_data = R"(C:\Users\T\AppData\Local)";
    in.configured_feed = "  https://updates.example.com/latest.json  ";
    auto d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::https_url && d.configured_used);
    assert(d.location == "https://updates.example.com/latest.json");
    assert(d.reason == FeedSourceReject::none);
    // Configured local path (spaces allowed) and relative path.
    in.configured_feed = R"(C:\Feeds\My DM\latest.json)";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::local_file &&
           d.location == R"(C:\Feeds\My DM\latest.json)" && d.configured_used);
    in.configured_feed = "feeds/latest.json";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::local_file && d.location == "feeds/latest.json");
    // Plain http / other schemes / malformed https are invalid natively.
    in.configured_feed = "http://updates.example.com/latest.json";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::invalid &&
           d.reason == FeedSourceReject::unsupported_scheme && d.location.empty());
    in.configured_feed = "ftp://updates.example.com/latest.json";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::invalid &&
           d.reason == FeedSourceReject::unsupported_scheme);
    in.configured_feed = "https://";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::invalid &&
           d.reason == FeedSourceReject::invalid_url);
    in.configured_feed = "https://user@updates.example.com/latest.json";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::invalid &&
           d.reason == FeedSourceReject::invalid_url);
    in.configured_feed = "C:\\Feeds\\\tlatest.json";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::invalid &&
           d.reason == FeedSourceReject::invalid_local_path);
    // No configured feed: %LOCALAPPDATA%\MyDM\releases\latest.json
    // (app/version.py:19-20,32-33); trailing separator is not doubled.
    in.configured_feed = "   "; // whitespace-only == unset (Python .strip())
    in.local_app_data = R"(C:\Users\T\AppData\Local\)";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::local_file && !d.configured_used);
    assert(d.location ==
           R"(C:\Users\T\AppData\Local/MyDM/releases/latest.json)");
    assert(default_feed_location(R"(C:\L)", "") ==
           R"(C:\L/MyDM/releases/latest.json)");
    // No LOCALAPPDATA: ~/AppData/Local fallback (app/version.py:19-20).
    in.local_app_data = "";
    in.home_dir = R"(C:\Users\T)";
    d = resolve_feed_source(in);
    assert(d.location ==
           R"(C:\Users\T/AppData/Local/MyDM/releases/latest.json)");
    // No base at all: invalid, never a guessed relative default.
    in.home_dir = "";
    d = resolve_feed_source(in);
    assert(d.kind == FeedSourceKind::invalid &&
           d.reason == FeedSourceReject::missing_base_path && d.location.empty());
    // Convenience overload agrees with the struct form.
    auto c = resolve_feed_source("", R"(C:\L)");
    assert(c.kind == FeedSourceKind::local_file &&
           c.location == R"(C:\L/MyDM/releases/latest.json)");
}

FeedFetchFacts fetch_ok() {
    FeedFetchFacts f;
    f.transport_ok = true;
    f.http_status = 200;
    f.content_type = "application/json; charset=utf-8";
    f.body = good_feed_json("1.1.0");
    f.signature_verification = SignatureVerification::verified;
    return f;
}
void feed_fetch_mapping() {
    auto ok = evaluate_feed_fetch(fetch_ok(), expected());
    assert(ok.accepted && ok.feed_reason == FeedFetchReject::none);
    assert(ok.has_manifest && ok.manifest.version == "1.1.0");
    assert(ok.manifest_decision.accepted());
    // Unreachable beats everything, even a perfect body.
    FeedFetchFacts f = fetch_ok(); f.transport_ok = false;
    auto d = evaluate_feed_fetch(f, expected());
    assert(!d.accepted && d.feed_reason == FeedFetchReject::unreachable_feed);
    // Non-200 (including a redirect status the caller did not follow).
    f = fetch_ok(); f.http_status = 404;
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::http_status_not_200 && !d.has_manifest);
    f = fetch_ok(); f.http_status = 301;
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::http_status_not_200);
    // A present non-JSON Content-Type is rejected even with a JSON body;
    // an absent Content-Type (local file) defers to the parse below.
    f = fetch_ok(); f.content_type = "text/html";
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::non_json_body);
    f = fetch_ok(); f.content_type = "";
    d = evaluate_feed_fetch(f, expected());
    assert(d.accepted);
    // Unparseable / empty bodies are non-JSON.
    f = fetch_ok(); f.body = "{bad json";
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::non_json_body && !d.has_manifest);
    f = fetch_ok(); f.body = "";
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::non_json_body);
    // Valid JSON that is not a manifest object / has wrong types: schema.
    f = fetch_ok(); f.body = "[1,2]";
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::schema_mismatch && !d.has_manifest);
    f = fetch_ok(); f.body = "{\"schema\":\"1\"}"; // schema never coerced
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::schema_mismatch && !d.has_manifest);
    f = fetch_ok(); f.body = "{\"schema\":1,\"size\":1.5}";
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::schema_mismatch);
    // Schema-1 manifest failing validation keeps the precise reason.
    f = fetch_ok(); f.body = good_feed_json("1.0.1"); // downgrade vs 1.0.2
    d = evaluate_feed_fetch(f, expected());
    assert(!d.accepted && d.has_manifest &&
           d.feed_reason == FeedFetchReject::manifest_rejected &&
           d.manifest_reason == RejectReason::downgrade);
    f = fetch_ok(); f.body = good_feed_json("1.0.2"); // same version
    d = evaluate_feed_fetch(f, expected());
    assert(!d.accepted && d.outcome == ManifestOutcome::no_update &&
           d.manifest_reason == RejectReason::same_version);
    f = fetch_ok(); f.body = good_feed_json("2.0.0");
    f.body.replace(f.body.find("\"schema\":1"), 10, "\"schema\":2");
    d = evaluate_feed_fetch(f, expected());
    assert(d.feed_reason == FeedFetchReject::manifest_rejected &&
           d.manifest_reason == RejectReason::unsupported_schema);
}

BackupMarkers good_backup() {
    BackupMarkers b;
    b.exe_present = true; b.exe_known_good = true;
    b.db_present = true; b.db_known_good = true;
    b.version = "1.0.2";
    b.exe_sha256 = std::string(64, 'c'); b.exe_size = 999;
    b.db_sha256 = std::string(64, 'd'); b.db_size = 888;
    return b;
}
StagedPlan good_plan() {
    StagedPlanInput in;
    in.manifest = valid_manifest();
    in.expected = expected();
    in.current_version = "1.0.2";
    in.signature_verification = SignatureVerification::verified;
    in.backup = good_backup();
    in.staging_dir = "updates/1.1.0";
    StagedPlan p = build_staged_plan(in);
    assert(p.allowed);
    return p;
}
HealthCheckFacts passing_health() {
    HealthCheckFacts f;
    f.exe_launch_checked = true; f.exe_launched = true;
    f.self_test_checked = true; f.self_test_passed = true;
    f.db_open_checked = true; f.db_opens = true;
    return f;
}
void executor_checklist_and_happy_walk() {
    StagedPlan plan = good_plan();
    assert(plan.package_size == 12345);
    ExecutorChecklist list = build_executor_checklist(plan);
    assert(list.allowed && list.reason == PlanRejectReason::none);
    assert(list.steps.size() == plan.steps.size());
    assert(list.package_sha256 == std::string(64, 'a') &&
           list.package_size == 12345 && list.current_version == "1.0.2");
    for (size_t i = 0; i < plan.steps.size(); ++i) {
        assert(list.steps[i].kind == plan.steps[i].kind);
        assert(list.steps[i].required_stage == plan.steps[i].stage);
        assert(list.steps[i].target == plan.steps[i].target);
        assert(!list.steps[i].overwrite_running_exe);
        assert(!list.steps[i].switches_registration);
    }
    assert(list.steps[0].entry_event == StageEvent::download_started);
    assert(list.steps[7].entry_event == StageEvent::install_started);
    assert(!list.steps[1].entry_event.has_value());
    assert(has_token(list.steps[1].required_facts, "downloaded_bytes_measured"));
    assert(has_token(list.steps[2].required_facts, "measured_sha256_matches_manifest"));
    assert(has_token(list.steps[7].required_facts, "app_exited_before_rename"));
    assert(has_token(list.steps[7].required_facts, "backup_db_marker_produced"));
    assert(has_token(list.steps[8].required_facts, "install_renamed_by_caller"));
    assert(has_token(list.steps[8].required_facts, "db_open_checked_and_opens"));
    // A refused plan yields a refused, empty checklist.
    StagedPlan bad = plan; bad.allowed = false; bad.steps.clear();
    bad.reason = PlanRejectReason::backup_identity_invalid;
    ExecutorChecklist refused = build_executor_checklist(bad);
    assert(!refused.allowed && refused.steps.empty() &&
           refused.reason == PlanRejectReason::backup_identity_invalid);
    // Happy walk: facts are produced between steps, state only via advances.
    ExecutorState state{Stage::manifest_validated, 0};
    ExecutorFacts facts;
    facts.backup = good_backup();
    auto step = [&](Stage expect_stage) {
        auto d = advance_executor(list, state, facts);
        assert(d.allowed && d.reason == ExecutorAdvanceReject::none);
        assert(d.from_stage == state.stage && d.to_stage == expect_stage);
        state = d.new_state;
        assert(state.stage == expect_stage);
        return d;
    };
    auto d0 = step(Stage::downloaded); // entry + completion events applied
    assert(d0.kind == PlanStepKind::download_to_staging && d0.step_index == 0);
    facts.downloaded_bytes_measured = true; facts.measured_size = 12345;
    step(Stage::downloaded); // verify_size: intermediate, stage unchanged
    facts.hash_measured = true; facts.measured_sha256 = std::string(64, 'A');
    step(Stage::downloaded); // verify_hash
    facts.signature = SignatureVerification::verified;
    step(Stage::verified);   // verify_signature completes verification
    step(Stage::staged);     // stage_verified_package
    step(Stage::staged);     // backup_current_exe
    facts.backup_exe_marker_produced = true;
    step(Stage::backed_up);  // backup_current_db
    facts.backup_db_marker_produced = true;
    facts.app_exited = true;
    step(Stage::health_check_pending); // install_by_rename
    facts.install_renamed = true;
    facts.health = passing_health();
    step(Stage::completed); // require_health_check
    assert(state.next_step_index == list.steps.size());
    auto tail = advance_executor(list, state, facts);
    assert(!tail.allowed && tail.reason == ExecutorAdvanceReject::no_next_step);
}

void executor_refusals() {
    ExecutorChecklist list = build_executor_checklist(good_plan());
    ExecutorFacts facts;
    facts.backup = good_backup();
    ExecutorState start{Stage::manifest_validated, 0};
    // Skip-ahead: requesting any step other than the next is refused.
    auto d = advance_executor(list, start, facts, 7);
    assert(!d.allowed && d.reason == ExecutorAdvanceReject::skip_ahead);
    d = advance_executor(list, start, facts, 1);
    assert(!d.allowed && d.reason == ExecutorAdvanceReject::skip_ahead);
    // Wrong stage for the next step is refused, requested index or not.
    ExecutorState wrong{Stage::downloaded, 0};
    d = advance_executor(list, wrong, facts);
    assert(!d.allowed && d.reason == ExecutorAdvanceReject::wrong_stage);
    // Registration switch is refused on any step.
    ExecutorFacts sw = facts; sw.switches_extension_or_host_registration = true;
    d = advance_executor(list, start, sw);
    assert(!d.allowed && d.reason ==
           ExecutorAdvanceReject::forbidden_registration_switch);
    // Walk to verify_size, then gate on measured bytes/size.
    ExecutorState at_size{Stage::downloaded, 1};
    d = advance_executor(list, at_size, facts);
    assert(!d.allowed && d.reason == ExecutorAdvanceReject::missing_required_fact &&
           d.missing_fact == "downloaded_bytes_measured");
    facts.downloaded_bytes_measured = true; facts.measured_size = 999;
    d = advance_executor(list, at_size, facts);
    assert(d.missing_fact == "measured_size_matches_manifest");
    facts.measured_size = 12345;
    assert(advance_executor(list, at_size, facts).allowed);
    // verify_hash gates on a measured hash matching the manifest hash.
    ExecutorState at_hash{Stage::downloaded, 2};
    d = advance_executor(list, at_hash, facts);
    assert(d.missing_fact == "hash_measured");
    facts.hash_measured = true; facts.measured_sha256 = std::string(64, 'b');
    d = advance_executor(list, at_hash, facts);
    assert(d.missing_fact == "measured_sha256_matches_manifest");
    facts.measured_sha256 = std::string(64, 'a');
    // verify_signature gates on a verified (not merely present) signature.
    ExecutorState at_sig{Stage::downloaded, 3};
    d = advance_executor(list, at_sig, facts);
    assert(d.missing_fact == "signature_verified_by_caller");
    facts.signature = SignatureVerification::failed;
    d = advance_executor(list, at_sig, facts);
    assert(!d.allowed && d.missing_fact == "signature_verified_by_caller");
    facts.signature = SignatureVerification::verified;
    // backup_current_db gates on the exe marker from the previous step.
    ExecutorState at_db{Stage::staged, 6};
    d = advance_executor(list, at_db, facts);
    assert(d.missing_fact == "backup_exe_marker_produced");
    facts.backup_exe_marker_produced = true;
    ExecutorFacts bad_db = facts; bad_db.backup.db_known_good = false;
    d = advance_executor(list, at_db, bad_db);
    assert(d.missing_fact == "current_db_known_good_marker");
    facts.backup_db_marker_produced = true;
    // install_by_rename: backed_up + markers + identity + app-exited,
    // and never as an overwrite of a running exe.
    ExecutorState at_install{Stage::backed_up, 7};
    d = advance_executor(list, at_install, facts);
    assert(!d.allowed && d.missing_fact == "app_exited_before_rename");
    ExecutorFacts over = facts; over.app_exited = true;
    over.would_overwrite_running_exe = true;
    d = advance_executor(list, at_install, over);
    assert(!d.allowed &&
           d.reason == ExecutorAdvanceReject::would_overwrite_running_exe);
    ExecutorFacts bad_backup = over; bad_backup.would_overwrite_running_exe = false;
    bad_backup.backup.exe_size = 0; // identity no longer known-good
    d = advance_executor(list, at_install, bad_backup);
    assert(d.missing_fact == "backup_identity_known_good");
    ExecutorFacts no_db_marker = facts; no_db_marker.app_exited = true;
    no_db_marker.backup_db_marker_produced = false;
    d = advance_executor(list, at_install, no_db_marker);
    assert(d.missing_fact == "backup_db_marker_produced");
    ExecutorState at_install_staged{Stage::staged, 7}; // not backed_up yet
    ExecutorFacts exited = facts; exited.app_exited = true;
    d = advance_executor(list, at_install_staged, exited);
    assert(!d.allowed && d.reason == ExecutorAdvanceReject::wrong_stage);
    // require_health_check gates on the renamed flag and all health facts.
    ExecutorState at_health{Stage::health_check_pending, 8};
    d = advance_executor(list, at_health, exited);
    assert(d.missing_fact == "install_renamed_by_caller");
    exited.install_renamed = true;
    d = advance_executor(list, at_health, exited);
    assert(d.missing_fact == "exe_launch_checked_and_passed");
    exited.health = passing_health(); exited.health.db_opens = false;
    d = advance_executor(list, at_health, exited);
    assert(d.missing_fact == "db_open_checked_and_opens");
    exited.health.db_opens = true;
    assert(advance_executor(list, at_health, exited).allowed);
    // The plan-level convenience wrapper agrees with the checklist advance.
    auto via_plan = advance_executor_for_plan(good_plan(), at_health, exited);
    assert(via_plan.allowed && via_plan.to_stage == Stage::completed);
    // A refused plan can never advance.
    StagedPlan bad; // default: not allowed, no steps
    d = advance_executor_for_plan(bad, start, facts);
    assert(!d.allowed && d.reason == ExecutorAdvanceReject::plan_refused);
}

AuthenticodeFacts authenticode_ok() {
    AuthenticodeFacts f;
    f.checked = true;
    f.chain_trusted = true;
    f.publisher = "ACME Code Signing Inc";
    f.expected_publisher = "ACME Code Signing Inc";
    f.measured_file_sha256 = std::string(64, 'a');
    f.manifest_sha256 = std::string(64, 'A'); // case-insensitive match
    return f;
}
void wintrust_mapping() {
    auto ok = wintrust_verdict(authenticode_ok());
    assert(ok.verdict == SignatureVerification::verified &&
           ok.reason == WinTrustReject::none);
    assert(signature_verification_from_wintrust(authenticode_ok()) ==
           SignatureVerification::verified);
    // Every missing/false fact fails closed.
    AuthenticodeFacts f;
    f = authenticode_ok(); f.checked = false;
    auto d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::not_checked &&
           d.reason == WinTrustReject::not_checked);
    f = authenticode_ok(); f.chain_trusted = false;
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::failed &&
           d.reason == WinTrustReject::chain_untrusted);
    f = authenticode_ok(); f.publisher = "";
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::failed &&
           d.reason == WinTrustReject::publisher_missing);
    f = authenticode_ok(); f.publisher = "TODO";
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::placeholder_key &&
           d.reason == WinTrustReject::placeholder_publisher);
    f = authenticode_ok(); f.expected_publisher = "placeholder";
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::placeholder_key);
    f = authenticode_ok(); f.publisher = "Other Signing LLC";
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::failed &&
           d.reason == WinTrustReject::publisher_mismatch);
    f = authenticode_ok(); f.publisher = "acme code signing inc"; // case-fold
    assert(wintrust_verdict(f).verdict == SignatureVerification::verified);
    // No configured publisher: the caller's match fact must assert it.
    f = authenticode_ok(); f.expected_publisher = "";
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::failed &&
           d.reason == WinTrustReject::publisher_not_confirmed);
    f.publisher_matches_expected = true;
    assert(wintrust_verdict(f).verdict == SignatureVerification::verified);
    // Hash facts: strings win over the asserted flag, both ways.
    f = authenticode_ok(); f.measured_file_sha256 = std::string(64, 'b');
    f.file_hash_matches_manifest = true; // flag cannot override a mismatch
    d = wintrust_verdict(f);
    assert(d.verdict == SignatureVerification::failed &&
           d.reason == WinTrustReject::hash_mismatch);
    f = authenticode_ok(); f.measured_file_sha256 = "not-a-hash";
    d = wintrust_verdict(f);
    assert(d.reason == WinTrustReject::hash_missing_or_invalid);
    f = authenticode_ok(); f.measured_file_sha256 = ""; f.manifest_sha256 = "";
    d = wintrust_verdict(f);
    assert(d.reason == WinTrustReject::hash_missing_or_invalid);
    f.file_hash_matches_manifest = true; // asserted-match path still works
    assert(wintrust_verdict(f).verdict == SignatureVerification::verified);
}

void elevation_wait() {
    ElevationWaitInput in;
    in.target_exe_path = R"(C:\Apps\MyDM\MyDM.exe)";
    // Unchecked writability fails closed to elevation (Python: always runas).
    auto d = elevation_wait_decision(in);
    assert(d.allowed && d.elevation_required && !d.wait_required &&
           d.immediate_rename_allowed && d.reason == ElevationWaitReject::none);
    in.install_dir_writable_checked = true; in.install_dir_writable = false;
    assert(elevation_wait_decision(in).elevation_required);
    in.install_dir_writable = true; // per-user install: no elevation needed
    d = elevation_wait_decision(in);
    assert(d.allowed && !d.elevation_required);
    // Running exe == target (case/separator-insensitive): wait, do not
    // rename now; an immediate rename request is refused outright.
    in.running_exe_path = "c:/apps/mydm/mydm.exe";
    d = elevation_wait_decision(in);
    assert(d.allowed && d.wait_required && d.would_overwrite_running_exe &&
           !d.immediate_rename_allowed &&
           d.reason == ElevationWaitReject::none);
    in.immediate_rename_requested = true;
    d = elevation_wait_decision(in);
    assert(!d.allowed && d.wait_required && !d.immediate_rename_allowed &&
           d.reason == ElevationWaitReject::would_overwrite_running_exe);
    in.immediate_rename_requested = false;
    in.running_exe_path = R"(C:\Apps\MyDM\.\MyDM.exe)";
    assert(elevation_wait_decision(in).wait_required);
    // A different running exe does not block the rename.
    in.running_exe_path = R"(C:\Apps\MyDM\MyDMUpdater.exe)";
    d = elevation_wait_decision(in);
    assert(d.allowed && !d.wait_required && d.immediate_rename_allowed);
    assert(windows_paths_equal(R"(C:\A\B.EXE)", "c:/a/b.exe"));
    assert(!windows_paths_equal(R"(C:\A\B.EXE)", R"(C:\A\C.EXE)"));
    assert(!windows_paths_equal("", ""));
    // Missing/invalid target is refused (elevation default stays closed).
    in.target_exe_path = "";
    d = elevation_wait_decision(in);
    assert(!d.allowed && d.reason == ElevationWaitReject::invalid_target_path);
    in.target_exe_path = "C:\\Apps\\MyDM.exe\n";
    d = elevation_wait_decision(in);
    assert(!d.allowed && d.reason == ElevationWaitReject::invalid_target_path);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "feed_resolution") feed_resolution();
    else if (name == "feed_fetch") feed_fetch_mapping();
    else if (name == "executor_happy") executor_checklist_and_happy_walk();
    else if (name == "executor_refusals") executor_refusals();
    else if (name == "wintrust") wintrust_mapping();
    else if (name == "elevation_wait") elevation_wait();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeUpdateFeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-update-feed-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "feed.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "feed.exe"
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

    def test_feed_source_resolution(self):
        self.check("feed_resolution")

    def test_feed_fetch_outcome_mapping(self):
        self.check("feed_fetch")

    def test_executor_checklist_and_happy_walk(self):
        self.check("executor_happy")

    def test_executor_advance_refusals(self):
        self.check("executor_refusals")

    def test_wintrust_verdict_fail_closed(self):
        self.check("wintrust")

    def test_elevation_and_pid_wait_decisions(self):
        self.check("elevation_wait")


if __name__ == "__main__":
    unittest.main()
