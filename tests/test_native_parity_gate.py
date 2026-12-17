"""Focused tests for the read-only native replacement-gate inventory.

These tests assert the gate currently reports BLOCKED for the known
unfinished items, so fixture coverage cannot silently pass as wired
engine behaviour. They run only native/parity_gate.py (pure file reads);
they do not build or run the preview exe and do not run the full suite.
"""

import hashlib
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "native" / "parity_gate.py"

EXPECTED_BLOCKERS = {
    # Queue persistence/fire-claims, the assembly-plan media executor, live
    # HLS reloads, validated probe redirects, the stage-L ffmpeg remux
    # path (media_dash_drm_remux_gaps), stage-K capture DNS pinning
    # (plan_connect + pinned_get_plan) and redirect validation, and the
    # stage-L updater wiring (run_update_check + detached launch) became
    # wired in main.cpp; ui_parity remains blocking by design (it cannot
    # go green on marker counts alone). Direct socket wiring cannot prove
    # proxy-side destination pinning or installed-switch behavior.
    "ui_parity",
    "download_dns_pinning",
}


def load_module():
    spec = importlib.util.spec_from_file_location("parity_gate", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_gate(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )


class TestNativeParityGate(unittest.TestCase):
    def test_script_exits_nonzero_and_reports_blocked(self):
        proc = run_gate()
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("BLOCKED", proc.stdout)
        self.assertIn("VERDICT: BLOCKED", proc.stdout)

    def test_json_report_names_expected_blockers(self):
        proc = run_gate("--json")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(report["verdict"], "BLOCKED")
        self.assertTrue(EXPECTED_BLOCKERS.issubset(set(report["blocking_gates"])))
        gates = {g["key"]: g for g in report["gates"]}
        for key in EXPECTED_BLOCKERS:
            self.assertIn(key, gates)
            self.assertTrue(gates[key]["blocking"], key)
            self.assertTrue(gates[key]["evidence"], key)

    def test_fixture_only_is_not_wired(self):
        report = load_module().build_report(ROOT)
        gates = {g["key"]: g for g in report["gates"]}
        # Capture DNS pinning is wired (plan_connect + pinned_get_plan in
        # the probe path); the wider download evidence is a separate gate.
        self.assertFalse(gates["capture_dns_pinning"]["fixture_only"])
        self.assertTrue(gates["capture_dns_pinning"]["wired"])
        self.assertFalse(gates["capture_dns_pinning"]["blocking"])
        # Updater wiring is present (run_update_check + detached launch).
        self.assertTrue(gates["updater_wiring"]["wired"], gates["updater_wiring"])
        self.assertFalse(gates["updater_wiring"]["blocking"])
        # Media planner is wired via build_assembly_plan in the executor.
        planner = gates["media_planner_wiring"]
        self.assertTrue(planner["wired"], planner)
        self.assertFalse(planner["blocking"], planner)
        self.assertIn("AssemblyPlan", "\n".join(planner["evidence"]))

    def test_probe_anonymity_and_dns_pinning_are_wired(self):
        gates = {g["key"]: g for g in load_module().build_report(ROOT)["gates"]}
        self.assertTrue(gates["capture_probe_anonymity"]["wired"])
        self.assertFalse(gates["capture_probe_anonymity"]["blocking"])
        self.assertTrue(gates["capture_dns_pinning"]["wired"])
        self.assertTrue(gates["capture_redirect_validation"]["wired"])
        self.assertTrue(gates["download_dns_pinning"]["blocking"])
        self.assertFalse(gates["download_dns_pinning"]["wired"])

    def test_fixture_inventory_and_installed_separation_present(self):
        report = load_module().build_report(ROOT)
        gates = {g["key"]: g for g in report["gates"]}
        self.assertFalse(gates["fixture_tests_present"]["blocking"])
        self.assertGreater(report["counts"]["test_native_files"], 0)
        self.assertFalse(gates["installed_separation"]["blocking"])
        self.assertIn("com.mydm.preview.host",
                      "\n".join(gates["installed_separation"]["evidence"]))

    def test_report_is_read_only_for_main_cpp(self):
        main_cpp = ROOT / "native" / "main.cpp"
        before = hashlib.sha256(main_cpp.read_bytes()).hexdigest()
        load_module().build_report(ROOT)
        self.assertEqual(before,
                         hashlib.sha256(main_cpp.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
