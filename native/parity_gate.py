#!/usr/bin/env python3
"""Read-only replacement-gate inventory for the native MyDM preview.

This script only reads text files under the repository root.  It performs
no network access, no registry access and no database writes, and it never
runs the preview executable or the test suite.

It distinguishes three different kinds of evidence:

* ``WIRED``   -- live engine code in ``native/main.cpp`` uses the fixture
  policy, with the SQL/network/UI markers named in each gate.
* ``FIXTURE_ONLY`` -- a ``*_parity.h`` helper and/or its fixture tests are
  present, but the live engine in ``main.cpp`` does not use them.
* ``BLOCKED`` -- replacement-blocking work is missing (``blocking: true``).

Vocabulary per gate: ``status`` is ``BLOCKED``/``WIRED``/``PARTIAL``/
``PRESENT``; ``fixture_only`` means test/header coverage exists without
wired engine behaviour; ``wired`` means the live markers were found.

Exit status is non-zero while any blocking gate remains.  Heuristics are
line-oriented text searches documented in ``native/PARITY_GATE.md``; they
prove presence of named markers, not runtime correctness.
"""

import argparse
import json
import re
import sys
from pathlib import Path

MAIN = "native/main.cpp"
QUEUE_H = "native/queue_parity.h"
QUEUE_PERSISTENCE_H = "native/queue_persistence.h"
SCHEDULE_PERSISTENCE_H = "native/schedule_persistence.h"
MEDIA_H = "native/media_parity.h"
CAPTURE_H = "native/capture_parity.h"
HTTP_H = "native/http_parity.h"
README = "native/README.md"
REGISTER_PS1 = "native/register-preview-host.ps1"

PLANNER_APIS = (
    "plan_manifest", "parse_hls", "parse_dash", "assembly_order",
    "range_header", "iv_for", "ManifestPlan", "DashPlan", "HlsPlaylist",
    "live_reload_descriptor", "new_live_segments", "to_assembly_plan",
    "to_assembly_item", "validate_manifest_plan", "select_variant",
    "build_assembly_plan", "AssemblyPlan", "LiveSession",
)


def read_text(root, rel):
    path = root / rel
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def refs(text, rel, pattern, limit=4, flags=0):
    """Return `rel:line: snippet` evidence strings for a regex (per line)."""
    out = []
    rx = re.compile(pattern, flags)
    for lineno, line in enumerate(text.splitlines(), 1):
        if rx.search(line):
            snippet = " ".join(line.split())[:160]
            out.append(f"{rel}:{lineno}: {snippet}")
            if len(out) >= limit:
                break
    return out


def count(text, pattern, flags=0):
    return len(re.findall(pattern, text, flags))


def gate(key, status, blocking, detail, evidence, fixture_only=False, wired=False):
    return {
        "key": key,
        "status": status,
        "blocking": bool(blocking),
        "fixture_only": bool(fixture_only),
        "wired": bool(wired),
        "detail": detail,
        "evidence": list(evidence),
    }


def build_report(root):
    root = Path(root)
    main = read_text(root, MAIN)
    queue_h = read_text(root, QUEUE_H)
    qp_h = read_text(root, QUEUE_PERSISTENCE_H)
    sp_h = read_text(root, SCHEDULE_PERSISTENCE_H)
    media_h = read_text(root, MEDIA_H)
    capture_h = read_text(root, CAPTURE_H)
    download_redirect_h = read_text(root, "native/download_redirect.h")
    readme = read_text(root, README)
    register = read_text(root, REGISTER_PS1)
    test_files = sorted(
        p.name for p in (root / "tests").glob("test_native*.py")
    ) if (root / "tests").is_dir() else []

    gates = []

    # ---------------------------------------------------------------- queue
    has_queue_h = ("#include \"queue_persistence.h\"" in main or
                   "#include \"queue_parity.h\"" in main)
    queue_uses = sorted(set(re.findall(
        r"(?:queue_parity|queue_persistence|schedule_persistence)::(\w+)", main)))
    queue_fixture = refs(queue_h, QUEUE_H, r"struct (Queue|Job|ScheduleState)\b", 3)
    queue_tests = "tests/test_native_queue_parity.py" in tests_set(test_files)

    # Durable position: a position column on native_jobs plus SQL writes.
    # The ALTER lives in queue_persistence.h column_migrations(); main.cpp
    # runs them and selects/writes queue_position.
    pos_ddl = bool(re.search(
        r"(ADD COLUMN\s+(queue_)?position\b|queue_position\s+INTEGER|"
        r"\bposition\s+INTEGER\s+NOT NULL DEFAULT -1)",
        main + "\n" + qp_h, re.I)) and "column_migrations()" in main
    pos_sql = bool(re.search(
        r"(UPDATE\s+native_jobs\s+SET[^;\n]*\bposition\b|"
        r"INSERT\s+(OR\s+\w+\s+)?INTO\s+native_jobs\([^)]*\bposition\b|"
        r"SELECT[^;\n]*\bqueue_position\b)", main, re.I))
    pos_wired = pos_ddl and pos_sql
    gates.append(gate(
        "queue_position_persistence",
        "WIRED" if pos_wired else "BLOCKED", not pos_wired,
        ("native_jobs position column and SQL writes found in main.cpp."
         if pos_wired else
         "No durable per-job queue position column/SQL in main.cpp "
         "(native_jobs schema/migrations have no position column)."),
        (refs(main, MAIN, r"CREATE TABLE IF NOT EXISTS native_jobs", 1)
         + refs(main, MAIN, r"ALTER TABLE native_jobs ADD COLUMN", 3)
         + refs(queue_h, QUEUE_H, r"position = -1|persisted native queue position", 2)
         + queue_fixture
         + [f"tests present: {test_files}" if queue_tests else
            "tests/test_native_queue_parity.py: NOT FOUND"]),
        fixture_only=bool(queue_h and queue_tests and not pos_wired),
        wired=pos_wired))

    manual_ddl = bool(re.search(
        r"(ADD COLUMN\s+manual_stopped\b|manual_stopped\s+INTEGER)",
        main + "\n" + qp_h, re.I))
    manual_sql = bool(re.search(
        r"(SET[^;\n]*manual_stopped|manual_stopped=\?)", main, re.I))
    manual_wired = manual_ddl and manual_sql
    gates.append(gate(
        "queue_manual_stop_persistence",
        "WIRED" if manual_wired else "BLOCKED", not manual_wired,
        ("manual_stopped column and SQL writes found in main.cpp."
         if manual_wired else
         "No durable manual-stop marker on native_queues in main.cpp; "
         "explicit Stop cannot block scheduled auto-start after restart."),
        (refs(main, MAIN, r"CREATE TABLE IF NOT EXISTS native_queues", 1)
         + refs(queue_h, QUEUE_H, r"manual_stopped", 3)
         + queue_fixture[:1]),
        fixture_only=bool(queue_h and queue_tests and not manual_wired),
        wired=manual_wired))

    fire_ddl = bool(re.search(
        r"(last_fired|schedule_last_fired|last_schedule_fire)",
        main + "\n" + qp_h, re.I))
    fire_wired = ("apply_schedule_start" in main and
                  "schedule_last_fired_key=?" in main and
                  "plan_schedule_fire" in main)
    schedule_json_ev = refs(main, MAIN, r"schedule_json", 3)
    gates.append(gate(
        "queue_schedule_fire_persistence",
        "WIRED" if fire_wired else "BLOCKED", not fire_wired,
        ("Persisted schedule-fire marker found in main.cpp."
         if fire_wired else
         "schedule_json (the schedule configuration) is persisted, but no "
         "schedule-fire marker (last_fired_key) is persisted in main.cpp, "
         "so a fired window can fire again after restart."),
        (schedule_json_ev
         + refs(queue_h, QUEUE_H, r"last_fired_key", 3)
         + (["no last_fired/schedule-fire marker found in native/main.cpp"]
            if not fire_ddl else [])),
        fixture_only=bool(queue_h and queue_tests and not fire_wired),
        wired=fire_wired))

    queue_keys = ("choose_starts", "commit", "schedule_decision",
                  "set_positions", "apply_schedule", "stop_queue",
                  "start_queue", "request_start", "column_migrations",
                  "status_from_string", "plan_schedule_fire", "QueueRow",
                  "JobRow")
    queue_key_uses = [k for k in queue_keys if k in queue_uses]
    wiring_wired = has_queue_h and bool(queue_key_uses)
    gates.append(gate(
        "queue_parity_wiring",
        "WIRED" if wiring_wired else "BLOCKED", not wiring_wired,
        (f"main.cpp includes queue_parity.h and uses {queue_key_uses}."
         if wiring_wired else
         "main.cpp does not include queue_parity.h and has no "
         f"queue_parity:: uses (found: {queue_uses or 'none'}); its own "
         "queue/schedule_json logic is live but is not the parity model."),
        (refs(main, MAIN, r"queue_parity", 3)
         + (["no queue_parity include/use found in native/main.cpp"]
            if not has_queue_h and not queue_uses else [])
         + queue_fixture),
        fixture_only=bool(queue_h and queue_tests and not wiring_wired),
        wired=wiring_wired))

    # ---------------------------------------------------------------- media
    media_uses = re.findall(r"media_parity::(\w+)", main)
    planner_uses = sorted({u for u in media_uses if u in PLANNER_APIS})
    planner_wired = bool({"plan_manifest", "ManifestPlan",
                          "build_assembly_plan"} & set(planner_uses))
    media_tests = "test_native_media_parity.py" in test_files
    gates.append(gate(
        "media_planner_wiring",
        "WIRED" if planner_wired else "BLOCKED", not planner_wired,
        (f"main.cpp uses the media planner {planner_uses}."
         if planner_wired else
         "main.cpp uses media_parity only for "
         f"{sorted(set(media_uses)) or 'nothing'} "
         "(valid_range_response/Resource), not the planner APIs "
         f"{list(PLANNER_APIS)}; the live executor is main.cpp's own "
         "MediaPlan/parse_media_playlist/parse_dash_plan."),
        (refs(main, MAIN, r"media_parity::", 4)
         + refs(main, MAIN,
                r"media_parity::(?:AssemblyPlan|build_assembly_plan|"
                r"LiveSession|plan_manifest|ManifestPlan)", 3)
         + refs(media_h, MEDIA_H, r"ManifestPlan plan_manifest|inline .*plan_manifest|"
              r"inline .*assembly_order|inline .*parse_hls\b", 3)
         + [f"tests present: test_native_media_parity.py={media_tests}"]),
        fixture_only=bool(media_h and media_tests and not planner_wired),
        wired=planner_wired))

    live_wired = planner_wired and bool(re.search(
        r"(LiveSession|live_session\.ingest|next_poll_delay_seconds)", main))
    gates.append(gate(
        "media_live_hls_reload",
        "WIRED" if live_wired else "BLOCKED", not live_wired,
        ("Live HLS snapshot/reload handling found in main.cpp."
         if live_wired else
         "No live HLS reload in main.cpp: parse_media_playlist requires "
         "EXT-X-ENDLIST (VOD only) and a live snapshot is not reloaded."),
        (refs(main, MAIN, r"EXT-X-ENDLIST|end_list &&|live.*reload|needs reloads", 4)
         + refs(media_h, MEDIA_H, r"live_snapshot|live_reload_descriptor|new_live_segments", 3)),
        fixture_only=bool(media_h and media_tests and not live_wired),
        wired=live_wired))

    rotation_wired = bool(re.search(
        r"(media_parity::iv_for|\binit_key\b|segment\.key\b|item\.key\b)", main))
    single_key = refs(main, MAIN, r"one key/IV for the|do not silently decrypt rotated", 2)
    gates.append(gate(
        "media_key_rotation_execution",
        "WIRED" if rotation_wired else "BLOCKED", not rotation_wired,
        ("Per-segment/per-map key execution markers found in main.cpp."
         if rotation_wired else
         "Live executor uses one key/IV for the whole file and rejects a "
         "changed key instead of executing per-segment rotation."),
        (single_key
         + refs(main, MAIN, r"method == \"AES-128\"|plan\.key_uri|plan\.key_iv", 3)
         + refs(media_h, MEDIA_H, r"init_key|iv_for\(const (Segment|FetchItem)", 3)),
        fixture_only=bool(media_h and media_tests and not rotation_wired),
        wired=rotation_wired))

    remux_wired = planner_wired and bool(re.search(r"ffmpeg|remux", main, re.I))
    drm_reject = refs(main, MAIN, r"if \(plan\.drm\) return \"error\"", 1)
    gates.append(gate(
        "media_dash_drm_remux_gaps",
        "WIRED" if remux_wired else "BLOCKED", not remux_wired,
        ("Planner wired and a remux/ffmpeg path present in main.cpp."
         if remux_wired else
         "Broader DASH/DRM/remux gaps remain: no ffmpeg/remux in main.cpp, "
         "DRM plans are rejected, and the planner DashPlan is one selected "
         "Representation (not A/V muxing). A local DASH parser exists."),
        (drm_reject
         + refs(main, MAIN, r"parse_dash_plan\(|SegmentURL|SegmentTimeline", 3)
         + refs(media_h, MEDIA_H, r"one selected Representation|not A/V muxing", 2)
         + [f"ffmpeg/remux occurrences in native/main.cpp: "
            f"{count(main, r'ffmpeg|remux', re.I)}"]),
        fixture_only=bool(media_h and media_tests and not remux_wired),
        wired=remux_wired))

    # -------------------------------------------------------------- capture
    # The extension host probe is anonymous: it never carries page Referer
    # identity to another origin, including across redirect hops.
    probe_anon = (
        bool(re.search(r"drop_referer_cross_origin", main)) and
        bool(re.search(r"current_referer\.clear\(\)", main)))
    gates.append(gate(
        "capture_probe_anonymity",
        "WIRED" if probe_anon else "BLOCKED", not probe_anon,
        ("Anonymous host probe policy is wired in main.cpp: a cross-origin "
         "hop clears the Referer instead of reducing it to an origin."
         if probe_anon else
         "Anonymous probe policy markers not found in main.cpp."),
        (refs(main, MAIN, r"drop_referer_cross_origin", 2)
         + refs(main, MAIN, r"current_referer\.clear\(\)", 1)
         + refs(capture_h, CAPTURE_H, r"probe_request_headers|intentionally anonymous", 3)
         + [f"capture_parity::probe_request_headers uses in main.cpp: "
            f"{count(main, r'probe_request_headers')}"]),
        fixture_only=False, wired=probe_anon))

    block_redir = refs(main, MAIN, r"block_redirects|WINHTTP_DISABLE_REDIRECTS", 4)
    # Stage-K/L wiring: capture probes follow redirects manually over the
    # pinned transport (no WinHTTP, so no auto-redirect to disable), and the
    # download transfer path disables WinHTTP redirects in
    # download_redirect.h and validates each hop there. Recognize both.
    redirect_wired = ("validate_redirect_target" in main and
                      "resolve_redirect_target" in main and
                      ("WINHTTP_DISABLE_REDIRECTS" in main
                       or "WINHTTP_DISABLE_REDIRECTS" in download_redirect_h
                       or "pinned_get_plan" in main))
    gates.append(gate(
        "capture_redirect_validation",
        "WIRED" if redirect_wired else "BLOCKED", not redirect_wired,
        ("Per-hop redirect Location validation markers found in main.cpp "
         "(pinned manual hops) and/or download_redirect.h (WinHTTP "
         "auto-redirects disabled, hops validated)."
         if redirect_wired else
         "Redirects are disabled on the probe/streamSizes paths, but no "
         "per-hop Location validation exists in main.cpp and other fetch "
         "paths do not disable redirects."),
        (block_redir
         + refs(main, MAIN, r"resolve_redirect_target|validate_redirect_target", 3)
         + refs(download_redirect_h, "native/download_redirect.h",
                r"WINHTTP_DISABLE_REDIRECTS|validate_redirect_target", 2)
         + (["no redirect-hop validation in native/main.cpp"]
            if not redirect_wired else [])
         + refs(capture_h, CAPTURE_H, r"disable automatic redirects|each redirect", 2)),
        fixture_only=False, wired=redirect_wired))

    dns_policy_main = count(main, r"public_probe_target")
    # Stage-K wiring superseded the fixture name: capture probes resolve
    # once per hop, validate every address with plan_connect, and dial the
    # validated IP via pinned_get_plan/pinned_https_get (direct-only;
    # proxied plans refused). The download-surface gate is separate.
    pin_wired = ("plan_connect" in main and
                 bool(re.search(r"pinned_get_plan|pinned_https_get|"
                                r"pinned_http_get", main)))
    gates.append(gate(
        "capture_dns_pinning",
        "WIRED" if pin_wired else "BLOCKED", not pin_wired,
        ("Capture probes validate every resolved address (plan_connect) "
          "and dial the validated IP (pinned_get_plan); other download paths "
          "are inventoried separately (not this gate)."
         if pin_wired else
         "capture_parity::public_probe_target is a pure fixture policy "
         "unused by main.cpp; is_public_url_native resolves and checks "
         "addresses, then http_fetch_text connects by hostname via "
         "WinHttpConnect, so the checked result is not pinned (TOCTOU). "
         "Only probe/streamSizes call the public check."),
        (refs(capture_h, CAPTURE_H, r"public_probe_target|must resolve \*every\* address|validated/pinned", 4)
         + refs(main, MAIN, r"plan_connect|pinned_get_plan|pinned_https_get", 4)
         + refs(main, MAIN, r"is_public_url_native|getaddrinfo|ip_is_private_text", 4)
         + refs(main, MAIN, r"WinHttpConnect\(session\.h, host\.c_str\(\)", 2)
         + [f"plan_connect/pinned_get_plan markers in main.cpp (capture "
            f"probe pinning): {'plan_connect' in main}/"
            f"{'pinned_get_plan' in main}; public_probe_target uses: "
            f"{dns_policy_main}"]),
        fixture_only=bool(capture_h and not pin_wired),
        wired=pin_wired))

    # --------------------------------------------------------------- updater
    not_impl_text = bool(re.search(r"automatic updates[^.]*not implemented", main, re.S))
    not_impl = refs(main, MAIN, r"automatic updates", 1)
    # Stage-L wiring: run_update_check on a worker thread + elevated
    # MyDMDetachedUpdater.exe launch after app exit (no literal legacy
    # marker names). Still gated on the stale "not implemented" text.
    updater_wired = bool(re.search(
        r"(MyDMUpdater|check_for_update|updater\.exe|tools\\mydm_updater"
        r"|run_update_check|MyDMDetachedUpdater)", main)) and not not_impl_text
    gates.append(gate(
        "updater_wiring",
        "WIRED" if updater_wired else "BLOCKED", not updater_wired,
        ("Native updater invocation markers found in main.cpp."
         if updater_wired else
         "No native updater wiring in main.cpp (the About text states "
         "automatic updates are not implemented); update/rollback is "
         "untested for the native preview."),
        (not_impl
         + refs(readme, README, r"update/rollback.*untested|Still untested: update", 2)
         + [f"app/updater.py present (Python reference): {(root / 'app/updater.py').is_file()}",
            f"tests/test_update_system.py present: {(root / 'tests/test_update_system.py').is_file()}",
            f"updater markers (run_update_check/MyDMDetachedUpdater/"
            f"MyDMUpdater/check_for_update) in main.cpp: "
            f"{count(main, r'run_update_check|MyDMDetachedUpdater|MyDMUpdater|check_for_update')}"]),
        fixture_only=False, wired=updater_wired))

    # ------------------------------------------------------------------- UI
    ui_evidence = [
        f"AppendMenuW occurrences in native/main.cpp: {count(main, r'AppendMenuW')}",
        f"CreateMenu/CreatePopupMenu occurrences: {count(main, r'CreateMenu|CreatePopupMenu')}",
        f"DialogBox/CreateDialog occurrences: {count(main, r'DialogBox|CreateDialog')} "
        "(native dialogs are custom CreateWindowExW windows)",
        f"WS_EX_DLGMODALFRAME dialog windows: {count(main, r'WS_EX_DLGMODALFRAME')}",
        f"CreateWindowExW occurrences: {count(main, r'CreateWindowExW')}",
    ] + refs(main, MAIN, r"open_add_link|WS_EX_DLGMODALFRAME|CreatePopupMenu\(\)", 3) \
      + refs(readme, README, r"does not reproduce every Python dialog", 1)
    gates.append(gate(
        "ui_parity",
        "PARTIAL", True,
        "Menu/custom-dialog inventory present, but counts alone do not "
        "prove parity with the Python UI and native/README.md states the "
        "preview does not reproduce every Python dialog/menu action. "
        "This gate intentionally cannot go green on marker counts alone.",
        ui_evidence, fixture_only=False, wired=False))

    # Inventory production wiring separately from the quarantined WinHTTP
    # harness branch. Neither source markers nor a CONNECT-by-name tunnel
    # prove the proxy dialed a validated origin address.
    download_host_connects = refs(
        main, MAIN, r"WinHttpConnect\s*\([^;\n]*host\.c_str\(\)", 12)
    download_header_connects = refs(
        download_redirect_h, "native/download_redirect.h",
        r"MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY|"
        r"unpinned_transport_not_permitted|download_proxy_policy::for_job|"
        r"proxied_probe::proxy_get|pinned_probe::pinned_get", 8)
    gates.append(gate(
        "download_dns_pinning",
        "BLOCKED", True,
        "Direct requests use validated IPs. Manual proxy requests delegate "
        "origin DNS; captures must refuse those routes. Link preview and "
        "Grabber have loopback HTTP tests. Pinned proxy CONNECT, public "
        "IPv6 and installed-switch proof remain outstanding "
        "(native/RUNTIME_SECURITY_MATRIX.md).",
        download_host_connects + download_header_connects
        + refs(readme, README, r"download DNS pinning remains", 1)
        or ["Actual download pinning requires runtime evidence, not marker counts."],
        fixture_only=False, wired=False))

    # ------------------------------------------------------- fixture / tests
    fixture_gates = [g for g in gates if g["fixture_only"]]
    gates.append(gate(
        "fixture_tests_present",
        "PRESENT", False,
        f"Fixture/helper test files present ({len(test_files)} test_native*.py). "
        "Presence is coverage of the *_parity.h helpers/preview fixtures, "
        "not evidence that the live engine is wired to them.",
        [f"tests/{name}" for name in test_files]
        + refs(readme, README, r"fixture tests|not yet.*live|not yet.*persisted", 3)
        + [f"fixture-only gates above: {[g['key'] for g in fixture_gates]}"],
        fixture_only=True, wired=False))

    preview_host = refs(register, REGISTER_PS1, r'hostName = "com\.mydm\.preview\.host"', 1)
    gates.append(gate(
        "installed_separation",
        "PRESENT", False,
        "Repository evidence keeps the preview separate "
        "(com.mydm.preview.host); this read-only script does not inspect "
        "the registry, the installed Beta, or the installed extension, "
        "so it cannot prove installed state is unchanged.",
        preview_host + refs(readme, README, r"com\.mydm\.preview\.host|"
                          r"installed extension continues|never migrates", 3),
        fixture_only=False, wired=False))

    blocking = [g["key"] for g in gates if g["blocking"]]
    return {
        "root": str(root),
        "verdict": "BLOCKED" if blocking else "READY",
        "blocking_gates": blocking,
        "gates": gates,
        "counts": {
            "gates": len(gates),
            "blocking": len(blocking),
            "wired": sum(1 for g in gates if g["wired"]),
            "fixture_only": sum(1 for g in gates if g["fixture_only"]),
            "test_native_files": len(test_files),
        },
    }


def tests_set(names):
    return {f"tests/{n}" for n in names}


def format_text(report):
    lines = [
        "MyDM native replacement gate (read-only inventory)",
        f"Root: {report['root']}",
        "",
    ]
    for g in report["gates"]:
        tag = g["status"]
        lines.append(f"[{tag}] {g['key']}"
                     + (" (fixture-only)" if g["fixture_only"] else "")
                     + (" (blocking)" if g["blocking"] else ""))
        lines.append(f"    {g['detail']}")
        for ev in g["evidence"]:
            lines.append(f"    - {ev}")
    lines.append("")
    lines.append(f"Blocking gates ({len(report['blocking_gates'])}): "
                 + ", ".join(report["blocking_gates"]))
    lines.append(f"VERDICT: {report['verdict']}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root", default=str(Path(__file__).resolve().parent.parent),
        help="repository root (default: parent of native/)")
    parser.add_argument("--json", action="store_true",
                        help="emit the report as JSON")
    args = parser.parse_args(argv)
    report = build_report(Path(args.root))
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        sys.stdout.write(format_text(report))
    return 1 if report["verdict"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
