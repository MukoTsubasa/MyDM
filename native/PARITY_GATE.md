# Native replacement gate — audit

> **Status update (19 December 2026):** The functional engine-parity stages
> are complete; `native/PARITY_STATUS.md` is the current status register.
> `ui_parity` and `download_dns_pinning` remain deferred at the user's
> request, so this gate still reports BLOCKED on those two. The audit below
> is retained as history, not as the current verdict.

> **Status update (18 December 2026):** Retained as historical audit
> evidence; the gate verdict is whatever `native/parity_gate.py` reports
> and is **not** cleared by the extension work. For current packaged
> Edge/Chromium extension and native-host claims (native-only
> `com.mydm.host`, popup status wording, size kinds, durable-ack
> manual/bulk rules, cold-start sync and extension-only staging),
> [`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md) is authoritative;
> earlier extension/desktop-window/HTTP-fallback statements below are
> superseded where they conflict. No native rebuild is implied.

> **Stage AQ note:** The historical audit below predates the current wiring.
> Run `python native/parity_gate.py --json` for the present verdict (currently
> 16 inventory gates, two blocking). After Stage AO's 562-test run,
> `ui_parity` remains open, and Stage AP explicitly adds
> `download_dns_pinning` as a separate blocker. Stage AP pins direct
> single/segmented transfers, their segment-eligibility/reprobe GETs, media,
> link-preview and grabber paths; `main.cpp` has no hostname `WinHttpConnect`
> left. The legacy hostname branch in `download_redirect.h` is compiled only
> with the test macro `MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY` (a
> production build fails closed with `unpinned_transport_not_permitted`), and
> IPv6 loopback HTTP/HTTPS transport now has isolated `pinned_probe.h`
> fixtures. This still does **not** establish that all downloads are pinned:
> manual CONNECT-by-name delegates DNS, so captures refuse it. Pinned
> proxy-CONNECT and the installed-switch runtime matrix remain unproven
> (see `native/RUNTIME_SECURITY_MATRIX.md`). The script is a
> read-only inventory, not a release sign-off or runtime security test.

_Last audited against the working tree via `native/parity_gate.py` (read-only)._
_Line numbers below are the evidence the script found at audit time; re-run the
script for current numbers._

## Verdict

**BLOCKED — the native preview is not a replacement yet.**

`python native\parity_gate.py` exits `1` and prints `VERDICT: BLOCKED`.
`python native\parity_gate.py --json` emits the same report as JSON
(`verdict`, `blocking_gates`, per-gate `status`/`blocking`/`fixture_only`/
`wired`/`evidence`) with the same exit code. The latest full suite passing
(282 tests) was against a **separate preview exe**
(`%TEMP%\opencode\MyDMNative-parity-latest.exe`); passing fixture/live
preview tests do not make the preview a replacement for the installed
Python 1.0.2 Beta. The installed Beta and extension must remain unchanged
(`com.mydm.host` stays the Python host; the preview registers only as
`com.mydm.preview.host`, `native/register-preview-host.ps1:8`).

The script is read-only: it opens text files under the repo root only. No
network, no registry, no DB writes, no preview-exe execution, no test run.

### Fixture coverage ≠ wired engine behaviour

`*_parity.h` headers have fixture tests (`tests/test_native_*_parity.py`,
11 `test_native*.py` files present at audit time). That coverage proves the
pure helpers behave as specified in isolation. A gate below is only
`WIRED` when `native/main.cpp` actually uses the helper **and** the
persistence/network markers named for that gate are present. Gates that
are `fixture_only` are blocked on wiring, not on helper correctness.

## Gates

| Gate | Status | Evidence (audit time) |
|---|---|---|
| `queue_position_persistence` | BLOCKED, fixture-only | `native/main.cpp:226` `native_jobs` schema + migrations at `:253ff` have no position column; no `position` SQL writes. Fixture: `native/queue_parity.h:57` `Job.position` ("persisted native queue position"), `tests/test_native_queue_parity.py`. Python reference `core/state.py:40,143` has `queue_position`. |
| `queue_manual_stop_persistence` | BLOCKED, fixture-only | `native/main.cpp:306` `native_queues` has no `manual_stopped` column. Fixture: `queue_parity.h:49` `manual_stopped`. Python: `core/state.py:67,145`. |
| `queue_schedule_fire_persistence` | BLOCKED, fixture-only | `schedule_json` **is** persisted (`main.cpp:321,324,435,517` — config only), but no `last_fired_key` marker in `main.cpp`; fixture `queue_parity.h:40,502,526`. Without it a fired window can re-fire after restart. |
| `queue_parity_wiring` | BLOCKED, fixture-only | `main.cpp` has no `#include "queue_parity.h"` and zero `queue_parity::` uses. Its own queue/`schedule_json` logic (Start/Stop queue, `save_queue`/`set_queue_schedule` at `main.cpp:450,506`) is live but is not the parity model (`choose_starts`, `commit`, `schedule_decision`, …). |
| `media_planner_wiring` | BLOCKED, fixture-only | `main.cpp` uses `media_parity::` only for `Resource` (`:2202`) and `valid_range_response` (`:2227`). Planner APIs (`plan_manifest`, `parse_hls`, `assembly_order`, `iv_for`, … in `media_parity.h:429,585,965`) are unused; the live executor is `main.cpp`'s own `MediaPlan`/`parse_media_playlist`/`parse_dash_plan` (`:2258,2266,2418`). |
| `media_live_hls_reload` | BLOCKED, fixture-only | Live parser is VOD-only: `return end_list && …` (`main.cpp:2330`), "execution still needs reloads" (`:2329`); no `live_snapshot`/`live_reload_descriptor`/`new_live_segments` in `main.cpp`. |
| `media_key_rotation_execution` | BLOCKED, fixture-only | One key/IV for the whole file, changed key rejected (`main.cpp:2290-2293`); no per-segment `iv_for`/`init_key` execution. Fixture: `media_parity.h:70,375,378`. |
| `media_dash_drm_remux_gaps` | BLOCKED, fixture-only | Local DASH parser exists (`parse_dash_plan`, SegmentURL/SegmentTimeline), but `if (plan.drm) return "error"` (`main.cpp:2575`), zero `ffmpeg`/`remux` in `main.cpp`, and planner `DashPlan` is "one selected Representation, not A/V muxing" (`media_parity.h:108`). |
| `capture_probe_anonymity` | **WIRED** (non-blocking) | `probe_size` drops the referer (`(void)referer`, `main.cpp:3856`) and fetches with `L""` (`:3859`). Note `capture_parity::probe_request_headers()` itself is fixture-only (0 uses in `main.cpp`); anonymity here comes from the empty-referer fetch. |
| `capture_redirect_validation` | BLOCKED | Redirects are disabled on probe/`streamSizes` paths (`block_redirects`/`WINHTTP_DISABLE_REDIRECTS`, `main.cpp:3793,3816-3817`), but there is no per-hop `Location` validation (no `WINHTTP_QUERY_LOCATION` in `main.cpp`) and other fetch paths do not disable redirects. |
| `capture_dns_pinning` | BLOCKED, fixture-only | `capture_parity::public_probe_target` (`capture_parity.h:409`, policy comment `:262-264`) has 0 uses in `main.cpp`. `is_public_url_native` (`main.cpp:3707`) resolves via `getaddrinfo` (`:3729`) and checks private addresses, but `http_fetch_text` then connects by hostname (`WinHttpConnect(…, host.c_str(), …)`, `main.cpp:3810`) — checked result is not pinned (TOCTOU re-resolution). Only probe/`streamSizes` call the public check (3 call sites). Caveat: `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS=1` test hook bypasses the check (`main.cpp:3708`). |
| `updater_wiring` | BLOCKED | No `MyDMUpdater`/`check_for_update` markers in `main.cpp`; About text: "automatic updates are not implemented" (`main.cpp:5469-5470`); `native/README.md:163` "Still untested: update/rollback". Python reference exists (`app/updater.py`, `tests/test_update_system.py`) but is not wired natively. Beware false hits: `db.update(...)`/`UpdateWindow` are not updater wiring and are excluded by design. |
| `ui_parity` | PARTIAL (blocking) | Inventory only: 62× `AppendMenuW`, 13× `CreateMenu/CreatePopupMenu`, 0× `DialogBox/CreateDialog` (custom `CreateWindowExW` dialogs, 1× `WS_EX_DLGMODALFRAME` `open_add_link` at `main.cpp:3625,3642`). Counts do not prove parity; `native/README.md:103` states not every Python dialog/menu action is reproduced. This gate intentionally cannot go green on counts alone. |
| `fixture_tests_present` | PRESENT (non-blocking) | 11 `tests/test_native*.py` files at audit time. Presence ≠ wired behaviour (see above). |
| `installed_separation` | PRESENT (non-blocking) | Repo keeps preview separate (`com.mydm.preview.host`, `register-preview-host.ps1:8`; `README.md:71-73`). The script does not inspect the registry/installed system, so it cannot prove installed state — verify separately before any switch. |

Blocking gates (12): `queue_position_persistence`,
`queue_manual_stop_persistence`, `queue_schedule_fire_persistence`,
`queue_parity_wiring`, `media_planner_wiring`, `media_live_hls_reload`,
`media_key_rotation_execution`, `media_dash_drm_remux_gaps`,
`capture_redirect_validation`, `capture_dns_pinning`, `updater_wiring`,
`ui_parity`.

## Exact sequence to unblock replacement

Do not switch the installer or the installed extension until **all** steps
pass and this gate reports `READY`:

1. **Queue persistence integration** — include `queue_parity.h` in
   `main.cpp`; add durable columns with migrations (`native_jobs`
   position, `native_queues.manual_stopped`, persisted
   `last_fired_key`/schedule-fire state); route Start/Stop/schedule
   decisions through `queue_parity` (`commit` = one transaction for
   status + membership + positions + markers, publish only after commit);
   prove survival across restart without double schedule-fire.
2. **Media executor wiring** — replace/augment the local `MediaPlan`
   executor with `media_parity::plan_manifest` + `assembly_order`;
   execute per-segment keys/`init_key` via `iv_for` (key rotation);
   implement live HLS reload (`live_snapshot` →
   `new_live_segments` until end) instead of VOD-only rejection; close
   broader DASH (multi-representation/A-V), DRM policy, and remux
   (`ffmpeg` or equivalent) gaps — or record an explicit scoped
   exclusion with user-visible errors, never silent wrong output.
3. **Capture pinning** — wire `public_probe_target` into every capture
   probe/fetch path; resolve once, validate **every** address, connect
   to the validated/pinned address (no hostname re-resolution, SNI/cert
   still bound to the original host); disable automatic redirects and
   validate each redirect hop (`Location` → public/pinned check) on all
   paths, not only probe/`streamSizes`; keep probes anonymous (no
   referer/cookies/Authorization).
4. **UI / updater** — complete Python↔native UI parity against a
   checklist (every dialog/menu/toolbar action, not marker counts);
   wire and test native update/rollback (including failure/rollback
   paths) without touching `com.mydm.host` or the installed Beta until
   the switch is explicitly approved.
5. **Full parity + resource comparison** — run the full suite against
   the candidate exe, legacy Python DB read-only compatibility,
   resumable multi-part/queue/capture/update-rollback parity tests;
   then compare idle private bytes, working set, CPU wakeups and
   installed size against the Python release under the same workload
   (`native/benchmark.py`). Only then consider switching the installer.

## Running / testing the gate

```powershell
python native\parity_gate.py            # human report, exit 1 while BLOCKED
python native\parity_gate.py --json     # machine report, same exit code
python -m unittest tests.test_native_parity_gate -v
```

`tests/test_native_parity_gate.py` asserts the script runs, reports
`BLOCKED`, exits non-zero, and names the known blocker keys above — so
the gate cannot silently go green when a fixture exists but wiring is
missing. Update that test only together with the wiring change that
removes the blocker (and the matching `native/README.md` text).

## Heuristic limits (false positives / negatives)

- Text searches prove marker presence/absence, not runtime correctness;
  a marker in a comment/string could false-positive a gate (counts are
  capped evidence, and wiring gates require the named API/column/SQL
  combinations, not a bare word).
- A future implementation using different names (e.g. a differently
  named fire-marker column or pinning API) will read BLOCKED until the
  script's marker list is updated in the same change — a deliberate
  fail-closed bias.
- `ui_parity` never passes on counts alone (see gate table); completing
  the UI requires replacing that heuristic with checklist evidence.
- `installed_separation` and `fixture_tests_present` are repository
  inventory only; neither proves installed-system state or test results.
- The script does not run the preview exe or any test; it complements,
  and does not replace, the 282-test suite run against the separate
  preview exe.
