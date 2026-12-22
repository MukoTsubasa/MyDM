# Native parity status

_Last updated: 21 December 2026._

This is the current status register for the native engine. It supersedes
stale statements in the historical audits and in older README text. Of those
audits, `PARITY_GATE.md` is the retained history, not the present verdict.
Open UI work is tracked in [`UI_PARITY.md`](UI_PARITY.md).

## Deferred by request

- **UI parity checklist** (dialogs, menus, actions, settings surfaces).
- **DNS pinning** (`download_dns_pinning` gate).

The user asked for both to be deferred and will test the UI surface
personally. `native/parity_gate.py` therefore still reports **BLOCKED** on
`ui_parity` and `download_dns_pinning`. Passing that inventory is not release
proof either way; it does not cover filename, refresh, sync, segmentation or
settings behaviour.

## Installer

- Canonical output: `native/out/release/`, kept as one ordered history.
- `build_setup.ps1` takes the next patch after the newest
  `MyDMNative-Setup-*.exe` there when `-Version` is omitted (helper:
  `native/release_version.ps1`, tested by `tests/test_release_version.py`).
  Pass an explicit version only for a deliberate rebuild.
- Latest package built from this line, **not installed**:
  `MyDMNative-Setup-1.0.15.exe`
  (SHA-256 `4CCF5515DC769910AF8A4D012F5E1D557A3685B2CDC437DA0815819DFA2F3609`).
- The app's About text still reports `1.0.2 Beta preview`; package versions
  advance independently of that label.
- Isolated test installers pass the installer suite without changing the real
  Program Files tree or MyDM registry keys.

## Audit coverage

Legend: **closed** = engine behaviour implemented and reviewed;
**residual** = implemented with a documented edge left; **deferred** as above;
**n/a** = no Python equivalent.

| Audit area | Status | Notes |
|---|---|---|
| Filename detection/resolution | residual | Server name resolved before transfer; explicit names preserved; numbered auto-variants and an explicit name identical to the URL placeholder remain heuristic. |
| File size detection/display | residual | Capture, Add URL preview and Content-Range totals persist; File Info probes asynchronously with captured Referer/Cookie/Basic auth. Exact-vs-estimated kind is not modelled. |
| Add URL behaviour | residual | Queue admission, responsive probe, stale-preview reset, category-aware duplicate path and refresh replacement are wired. Dialog parity (e.g. Download Later) is UI work. |
| Browser download interception | residual | Updated extension; capture size/threads persisted; capture enablement independent of File Info; takeover waits for host persistence. Live Edge takeover is not automated. |
| Download File Info workflow | residual | Dialog, async probe, auth replay and shared duplicate policy exist; broad dialog parity deferred. |
| Automatic download starting | closed | Startup restores queue processing, runs the scheduler pass immediately, honours manual stop and fires `start_on_startup` once. |
| Error reporting/handling | closed | Bounded message/code persisted; HTTP/range/disk/IO/integrity classification; deduplicated failure dialog; refresh offer after failed Resume; true peer-progress detection. |
| Refresh download address | closed | One browser-assisted wait at a time; each offered capture is probed once off the UI thread through the normal pinned path with its own evidence and classified as same-resource, name-only, size-only or a bounded error. Same-resource and verified mirrors preserve progress (rename is a prompt), a size change prompts before a journaled replacement swap, and errors keep waiting while the capture returns to its normal File Info/start flow. |
| Automatic expired-link recovery | closed | Only `NEEDS_REFRESH`/`AUTH_REQUIRED`, once per attempt, source page preferred, no refresh for disk/IO/404/5xx/generic, partial guarded by validator/length. |
| Queue admission/execution | closed | Global and per-queue limits, stopped-queue one-job override, running-queue order, startup processing. |
| Queue completion/failure rules | closed | Completion detaches and compacts transactionally; sync members are retained; new failures sink to the error section with bounded retries. |
| Scheduled downloads | closed | Persisted fire markers, startup reconciliation, manual-stop precedence, schedule-window gating. |
| Periodic synchronization queues | residual | Sync queue kind, retained completed members, next-check/ETag/Last-Modified, conditional recheck, 304 reschedule, changed-file backup/requeue and restart persistence. Sync UI is limited to existing scheduler fields. |
| Dynamic segmentation | residual | Donor-at-committed-cursor handoff, idle-worker stealing, configured/per-host caps, 32-segment bound and reset-epoch safety. >8-worker stress and some failure paths are not exercised. |
| Resume/connection changes | residual | Changed thread counts preserve bytes; helpers steal work; validator/If-Range and partial preservation hardened; real mid-transfer resume proved on the 480p file. |
| Temporary file management | residual | Durable per-job partial identity, unique temp names, legacy adoption without theft, temp-dir changes preserved. Pre-S8 unowned partials remain ambiguous. |
| Disk space protection | residual | Both volumes checked with 5% headroom and partial subtraction before truncation; media writes/assembly guarded. A real full volume is not simulated. |
| Duplicate download handling | residual | One shared classifier across capture/manual/File Info/grabber; automatic paths number, interactive paths prompt. Prompt parity is deferred UI work. |
| Category/destination routing | residual | Shared Store-level category destination, containment, checked folder creation, consistent across capture/grabber/manual. UNC/no-root edges remain. |
| Progress windows | residual | Per-download progress, pause/cancel, details toggle and normal/minimized/none settings. Per-connection failure text is still limited. |
| HTTP authentication/session | residual | Basic site logins via DPAPI, same-origin header retention, cross-origin stripping, 401/407 classification. No Digest or proxy-credential prompt (Python has none either). |
| File integrity verification | residual | SHA-256 computed and stored; expected-checksum verification has no reachable producer in either implementation. |
| Settings enforcement | residual | `server_file_date`, `ignore_last_modified`, temp/disk and partial-path settings are applied in the engine; Options-dialog parity is deferred. |
| Media downloads | closed | Exceeds Python: live HLS reload, per-segment key rotation, DASH live, AES-128, DRM refusal and ffmpeg remux. A/V muxing exists in neither. |
| File management/Explorer | residual | Recycle bin, Open with, CF_HDROP drag-out and handle-based moved-file adoption. Minor COM/path edge cases remain. |
| Scheduler interface | deferred | Engine scheduling is done; full Scheduler/Queues dialogs are part of the UI-parity deferral. |
| Basic speed limiting | closed | Per-job and global limits; CLI resume honours the persisted job limit. |
| Basic multithreaded downloading | closed | Segmented workers with dynamic rebalancing. |
| Grabber projects | closed | Substantially implemented, with shared category and duplicate policy. |

## Real-site verification

The supplied example page's **480p** source is a direct MP4 of
**4,184,143 bytes** (under the 5 MiB test cap), served with byte ranges.

- Capture through the real extension worker and native host persisted the
  exact URL, a sanitized `.mp4` filename, size 4,184,143, 8 threads, queue and
  category.
- File Info probe returned 4,184,143.
- Full download SHA-256:
  `677dc8b5dcd5c8da3b832088846e1f2234966588f32f93498634e5a5a7c9278f`,
  matching the reference.
- A throttled run was interrupted after 1,078,270 committed bytes, recovered,
  and resumed. Committed ranges were byte-identical in the final file, progress
  never decreased, and the final hash matched.
- The run found and fixed a real Schannel defect: unconsumed handshake bytes
  were dropped when a server's TLS flight arrived fragmented. The fix was
  independently reviewed.
- Extension tests: 28/28 worker and 6/6 popup UI. Live Edge takeover was not
  exercised.

## Remaining low-severity backlog

- Refresh/partial backup crash windows are not auto-restored on next launch.
- `page_key` has minor divergences from Python for embedded whitespace and a
  lone trailing `?` (fail-safe rejections only).
- Media jobs have no reachable Last-Modified source for `server_file_date`.
- Some COM contract details in the drag data object are minimal but tolerated.
- The pre-S8 partial with no stored owner anywhere is inherently ambiguous.

## 19 December 2026 — KVS-style captures (Phase 1/2)

- Cross-origin download hops now retain browser-neutral headers (UA, Accept,
  Accept-Language, Origin, Sec-Fetch-*, Upgrade-Insecure-Requests) and reduce
  the captured Referer to its origin; credentials/session fields and Range/
  framing headers are still dropped. The ranged branch used the same blanket
  clear via `keep_captured_headers` and now uses the shared filter too.
- Captured jobs persist the pre-redirect (get_file) URL; a signed final URL is
  carried only as a `finalUrl` hint. Dedup-by-capture-id and public-only/
  provenance gates are unchanged. No 403 mapping change was needed: 403 is
  already `NEEDS_REFRESH` (except with peer progress, where it is SERVER_BUSY).
- Automatic names use one shared resolver (Content-Disposition, media-named
  original URL path, decoded `file=`/`filename=`/`name=`, page title + MIME,
  then legacy fallbacks) with a script-extension guard for video/audio MIME.
  User-chosen names are untouched.
- Extension: `media`/`xmlhttprequest` are watched, partial Range is never
  replayed, bulk enqueue prefers observed evidence, `mediaDetected` carries
  `originUrl`, and content candidates merge by that origin.
- Verified: zig syntax check (no new warnings), Python C++-fixture suites and
  all Node tests. Windows-only EXE/bridge tests were not runnable (no adjacent
  `native/out/MyDM.exe`).

Streaming follow-ups:

- Manifest captures (by URL suffix or body prefix) now route to the `media`
  action on both the native dispatcher and the extension, instead of being
  rejected by plain `enqueue`.
- Manifest bodies are classified by prefix (HLS `#EXTM3U`, DASH `<MPD>` after
  an optional XML declaration) regardless of URL or MIME. The body bridge
  carries DASH bodies too; oversized/truncated bodies are still dropped whole
  within the unchanged 128/200/256 KiB budgets.
- Multi-Period DASH selects the longest Period (live still refuses it).
- An optional `max_resolution` setting caps the chosen HLS variant / DASH
  Representation height; absent/0 keeps the old highest-bandwidth behaviour.
  The setting and selection plumbing exist, but there is no File Info picker
  control for it yet (the dialog UI is part of the deferred UI-parity work).
- Not done: separate audio/video track download and mux (3.3). `AssemblyPlan`
  is a single byte stream with no track model, so this is a larger design
  change than the other items and was left out deliberately.

## 20 December 2026 — cross-volume finish, captured resume, signed-link hint

- Cross-volume completion: `file_relocation::move_across_volumes` keeps
  `MoveFileExW(..., 0)` (atomic, no overwrite) and, on
  `ERROR_NOT_SAME_DEVICE`, copies into a unique sibling `<dst>.mydm-tmp`,
  verifies the size, flushes, renames (still refusing an existing target) and
  deletes the source. Disk-full maps to `DISK`; other failures stay `IO` with a
  bounded "(error N)" message (no paths). `publish_completed_partial` and the
  finished-file routing/user-move sites use it. A partial that is already the
  full expected size is republished on Resume instead of re-downloaded.
  Remaining `MoveFileExW` on flag 0 are same-folder backup renames; the
  partial-identity move keeps `MOVEFILE_REPLACE_EXISTING` on purpose.
- Captured resume: the eligibility probe now replays the same filtered
  cross-origin headers as the download path (Referer reduced to origin,
  credentials dropped) and, for captured jobs after a clean one-byte 206 with
  no ETag/Last-Modified, uses a synthetic `size:<total>` validator. It is never
  sent as If-Range; `assess_response` re-confirms it by total; a changed total
  restarts. Manual jobs still require a real validator.
- Signed-link hint: the captured final URL is stored with its capture time and
  a fixed 300 s TTL (`kSignedLinkHintTtlSeconds`). A fresh hint is tried once on
  start/resume as a local URL override (never persisted, same route/DNS/
  pinning/provenance gates); a refreshable failure (401/403/410) drops it for a
  single durable re-resolve, then the existing browser-assisted refresh.
- Verified: zig syntax check (no new warnings), 153-test broad batch and the
  full Python discover suite. Windows-only EXE/bridge tests were skipped (no
  isolated build); the real two-volume copy is a Windows-only manual check.

## 20 December 2026 — completion popup, source link, expired-link refresh

- The "Download complete" popup no longer auto-closes after 8 s; it stays
  until the user opens the file/folder, dismisses it, or turns notifications
  off.
- In File Properties, "The web page from which this file was obtained" is a
  clickable link (hand cursor, `SS_NOTIFY`) for every row, legacy included, and
  prefers the page captured by the browser over a Referer fallback.
- Expired signed links are refreshed from the captured page. When the page
  only repeats the durable URL (a `get_file`-style link), the durable URL is
  re-probed once so a fresh signed redirect is obtained, without mutating the
  stored URL or partial. The existing browser-assisted refresh and the
  once-per-attempt bound are unchanged.
- Verified with a local loopback fixture up to 6 MiB: an expired link (403) is
  refreshed from the page, the fresh link is probed and the 6 MiB file
  completes with the reported size. No real site is contacted. Source
  invariants cover the popup, the link and the bounded fallback; the actual
  link click is UI-only and not automated.

Extension capture (signed progressive video, no manifest):

- A progressive `remote_control.php`-style response served as `video/mp4` is
  now reported to the content script even without a manifest pair (pairing is
  metadata only). Previously the null pair dropped it.
- The media-extension match now also terminates on `&`, so a signed URL like
  `...mp4&token=...` is recognised by the DOM scan and the fetch/XHR hooks.
- Observed bulk captures forward response headers, so the server's
  `Content-Disposition` name reaches the native resolver and outranks the
  URL/query guesses.
- File Properties shows the source page as a blue hyperlink (not just
  clickable), and the toolbar Stop tile is accent-blue while the selected
  download is active.
- Verified: Node worker tests (41 passing) cover the progressive-video
  notification, the `&`-terminated media match and the forwarded
  Content-Disposition; the 6 MiB loopback test also asserts the final file is
  named from Content-Disposition. The real page cannot be exercised here, so
  capturing it in the live browser remains a manual check.

## 20 December 2026 — window controls, IDM-style connect/resume (partial)

Window/dialog:
- The completion popup has a header close button; the progress window gained a
  minimize box; File Info is no longer modal to the main GUI (parent is not
  disabled or re-foregrounded) and centers on the monitor work area when the
  main window is minimized; the Stop tile's blue accent no longer paints a
  hover fill.

Connect/resume brief (partial):
- Done (A1): `request-watcher.js` keeps the FIRST leg's safe headers and
  cookies in `originRequestHeaders`/`originCookies`, never overwritten by
  later redirect legs; the last-leg fields are unchanged.
- Done (A2): the capture DTO carries those fields; `capture_parity` normalizes
  them with the same allowlist and injection checks. Old clients/rows without
  them behave exactly as before.
- Done (pure): `http_parity::classify_connect_attempt`, `connect_backoff_ms`
  (N=4, 1/2/4 s, Retry-After capped at 30 s) and
  `link_parity::same_resource_candidate` (refresh matching ignores signed
  query differences), with C++ fixture tests.
- Not done: binding origin evidence to the durable URL for replay (A3), the
  actual connect/Send-GET loop and in-memory phase text (B), and wiring the
  refresh matcher (C). These need deeper changes to `run_download_once` and the
  progress UI than fit this pass; the pure decisions above are the seam they
  will use.

## 20 December 2026 — signed-CDN capture and refresh

- Redirect-target reprobes (segmented and single-stream) and the restart
  guard now replay the capture's filtered headers. A headerless reprobe to a
  hotlink-protected target was rejected and surfaced as a fatal
  `HTTP 302 (reprobe_failed)`; the probe's cross-origin hop applies the same
  filter as the transfer (origin Referer, browser-neutral fields, no
  credentials).
- The cross-origin probe hop and the anonymous probe path reduce a Referer
  to its origin instead of dropping it entirely; `probeSizes` now forwards
  the page Referer it is given.
- `filename_from_url` no longer erases the last path segment of a URL that
  ends in a slash (`.../<name>.mp4/?token=...`), so preparation recognises
  its own placeholder.
- Shared name resolver: opaque storage-token stems (long hex/token names and
  generic script endpoints) lose to a real page title; `|` in a title
  becomes `-`. The title comes from the capture description, or from the
  source page's `<h1>`/`<title>` for Add URL and preparation when the
  server's own names are opaque. A human server name still wins.
- Expired-link refresh probes the ranked page candidates instead of
  requiring fingerprint equality first (a durable link and its signed CDN
  target share no token identity), scores them by fingerprint match,
  known-size match and quality, and probes with the source page as Referer.
- Extension: `showFileInfo` and manual enqueue attach the browser's real
  observed evidence when the watcher has it (durable URL kept as the job
  URL, signed target as the hint, origin-leg headers/cookies, response
  headers, exact size). The floating button/list is limited to the file of
  the video actually playing. `|` in a title becomes `-`.
- Verified: a loopback two-origin fixture (durable link requiring a
  Referer, signed CDN redirect also requiring one, opaque names, expiry)
  covers the File Info probe, the durable 6 MiB download with the title
  name, the 8-thread segmented path and expired-link refresh by size
  (`tests/test_native_signed_cdn_refresh.py`); a real-site 6 MiB live check
  of the durable and expired-refresh paths matched the reference bytes.

## 20 December 2026 — connect/Send-GET loop (A3/B/C wiring)

- A3: origin-leg headers/cookies are stored per job (`capture_origin_headers_*`,
  `capture_origin_cookies_*`), replayed only on the durable first hop (a local
  row copy, never persisted), and deleted with the job. Hint attempts keep the
  final-leg evidence. The transfer's cross-origin filter still drops
  Cookie/Authorization on later hops.
- B: `run_download` wraps the durable attempt in a bounded Connecting ->
  Send GET loop (`kConnectAttempts = 4`, backoff 1/2/4 s, Retry-After capped at
  30 s, stop polled every 50 ms). The Status column shows an in-memory overlay
  ("Connecting...", "Send GET (k/4)") that masks the transient `error` between
  passes and disappears once payload arrives or the job ends; it is never
  persisted. Expiry-class failures fall through to the existing single
  `refresh_expired_link`; disk/IO/integrity/http-fatal/pinning do not loop.
  Queue-level backoff still runs only after `run_download` returns.
- C: the refresh wait already matches on `link_parity::fingerprint(row.url)`
  (signed query ignored), so `same_resource_candidate` was left unwired as
  equivalent; a successful refresh now clears the stale signed hint.
- Remaining: the interactive accept path does not yet replace the stored
  origin evidence from the fresh DTO (C2 second half); the loop diagnostic is
  the attempt counter in the phase text, not a separate tooltip.
- Verified: zig syntax check (no new warnings) and source-invariant tests
  (`tests/test_native_connect_phase.py`) plus the http/link/capture fixtures.
  The loop's real network behaviour is Windows/EXE-only and not run here.

## 20 December 2026 — download pacing trace and group commit

- Diagnostic trace (opt-in, off by default): set `MYDM_DOWNLOAD_TRACE=1` and
  optionally `MYDM_DOWNLOAD_TRACE_DIR=<folder>` (default
  `%LOCALAPPDATA%\MyDM`), reproduce the download, then send
  `download-trace.log` (bounded at 4 MiB, rotated to `.log.1`). It samples each
  job every 250 ms: bytes, per-slot deltas, workers, plan-mutex wait, flush and
  SQLite checkpoint time, connects, splits, connect phase/attempt, HTTP status
  classes and `WM_UPDATED` posts; a `summary` line records stalls (>= 500 ms
  with no bytes), p50/p95/max flush ms and failed connects by class. It never
  records URLs, paths, headers, cookies or tokens.
- H1 group commit (`download_tuning::kGroupFlushIntervalMs = 2 s`): workers
  advance their in-memory cursor; one `FlushFileBuffers` per job interval, with
  forced flushes at pause, handoff, finish and shutdown. The cursor captured
  before the flush is the one written to SQLite; a skipped flush persists
  nothing, so a checkpoint can never exceed durable bytes.
- H2/H3 coalesced writes (`kWriteCoalesceBytes = 1 MiB`): 64 KiB network reads
  are buffered and written as one seek+write under the plan mutex, flushed at
  buffer-full, pause, handoff, finish and reset.
- H4 split gate (`kSplitIntervalMs = 3 s`, `kSplitSecondsOfWork = 4 s`, floor
  `kMinSplitBytes = 256 KiB`); H5 session connection step-down
  (`kCapturedConnectionCeiling = 4`); H6 progress-aware reconnect
  (`kProgressReconnects = 8`); H7 `WM_UPDATED` coalescing
  (`kUiUpdateCoalesceMs = 500`).
- Verified: pure-header harness plus source invariants
  (`tests/test_native_download_tuning.py`), zig syntax check (no new warnings),
  and EXE suites against a private build: dynamic segments (8/8), download
  transfer/fetch (22/22). `test_native_resume_checkpoint` still has the same two
  failures it has at HEAD (interrupted-response exit code and /refuse request
  count); they are pre-existing and unrelated to this change.

## 20 December 2026 — transfer follow-up: drain, group commit, pressure, resume proof

- Part 0: the user's configured thread count now wins. There is no fixed
  captured-jobs cap; `connection_ceiling(configured, adaptive)` only applies a
  session step-down. Splits are rate limited to 1 s and an idle helper may take
  any tail >= 256 KiB; the 1.5 s worth-of-work rule applies only when helpers
  are busy.
- Part 1: writes drain when the buffer is full OR after `kWriteDrainMs = 250`;
  a per-attempt guard drains on every exit path, and pause/finish force a
  checkpoint. `received_counter` (buffered included) drives UI/speed,
  split-rate and reconnect decisions; `progress_counter` (committed) drives
  persisted cursors. Trace gained `buffered_peak` and `max_commit_gap_ms`.
- Part 2: each slot publishes `committed`; one flusher per
  `kGroupFlushIntervalMs` (now 1 s) snapshots all slots, flushes once, then
  persists every snapshot in one `Store::checkpoint_many` transaction guarded
  by the plan epoch. Forced saves remain per worker. Cross-handle durability
  relies on the documented FlushFileBuffers behaviour (all buffered data for
  the file).
- Part 3: `HostPressure` policy in `download_tuning.h`: pressure only with
  >= 2 active connections, expiry/hotlink 403 excluded, transport needs 3
  events/60 s, one step per 30 s cooldown, floor 2 (1 for explicit 429 or
  repeated 503/509), recovery one level after 60 s quiet. Session-only.
- Part 4: the two resume-checkpoint failures were a real regression from
  `7661853` (connect loop retried expiry failures without refreshing). The loop
  now leaves expiry to the single post-loop refresh. The interrupted-response
  test was updated to assert in-process Range/If-Range resume to completion,
  with the crash test below covering cross-process resume.
- Part 5: new `tests/test_native_transfer_resilience.py` hard-kills and resumes
  6 runs (threads 1/4/8, seeds 100/101/400/401/800/801, kill at 1-2 MiB of a
  4 MiB body) with final SHA-256 equality, plus a 64 KiB/s slow-link test that
  asserts committed progress gaps <= 1.5 s, `buffered_peak < 512 KiB`, no
  forbidden text in the trace and a negative-control rationale (without the
  drain a 1 MiB buffer at 16 KiB/s would stall ~64 s).
- A/B against 41874fe on the same throttled loopback fixture (8 threads,
  per-connection 256 KiB/s): 2.123 s vs 2.156 s (+1.6%); fast local: 0.244 s vs
  0.248 s (+1.6%). Both within 5%; server peak was 8 connections on the
  throttled run and the trace reported workers=8, split=0.
- Remaining: the live 429 fixture where a running job converges to the new
  ceiling is not added; the pressure policy is covered by pure tests and the
  ceiling currently reshapes the next attempt/job rather than the running pool.

## 20 December 2026 — progress taskbar window, signed-CDN matrix, host profile

- Progress window: it is now an independent top-level window (no owner) with
  `WS_EX_APPWINDOW`, so it has its own taskbar button and no longer stays above
  the main GUI when that is maximized or clicked. `ITaskbarList3` shows the bar
  on that button, yellow (`TBPF_PAUSED`) while paused, and clears on close.
- Start Menu: the installer already creates `Uninstall MyDM.lnk` beside
  `MyDM.lnk`; the installer test now asserts that exact entry instead of only
  counting two links.
- Signed-CDN matrix: the loopback server moved to
  `tests/support/signed_cdn_fixture.py` with a `Mode` dataclass and
  privacy-safe counters. The original four tests keep their meaning. Passing
  modes: M2 (captured cookie reaches only the durable origin), M4 (UA/Origin
  positive and negative), M5 (multi-hop Referer), M6 (no validators on a
  captured stream), M7 (Range ignored), M8 (429 connection cap), M9
  (mid-transfer drop), M10 (token expiry mid-body), M11 (non-static page fails
  closed). M3 is skipped: per-connection re-resolution of a single-use signed
  link is not implemented, so the app fails closed with `NEEDS_REFRESH` and
  keeps the partial. M12 (tokenised HLS) is skipped: the HLS re-resolution path
  is not wired into this fixture.
- Captured provenance (A3): M2 and M6 run through the gated/pinned path using
  the existing `MYDM_PRIVATE_HOST_FIXTURES` build and
  `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS=1`. A source test proves the hook is inside
  that compile-time guard, and scans the release EXE to prove the environment
  name is absent from it.
- Real bug found by M7: the redirect reprobe rejected a range-ignoring 200,
  turning a valid fallback into `reprobe_failed`. It now accepts a bounded 200
  with a positive Content-Length so the existing redirect policy restarts zero
  through the gated reset.
- Learned host profile (partial): additive `native_host_profiles` table keyed
  by hostname, storing only tri-state header facts, range/validator presence,
  a safe connection count, EWMA link lifetime, success/failure counts and a
  timestamp. TTL is 30 days, cap 256 rows, with a "Clear Learned Host
  Profiles" Tools action. A learned lifetime can only make a signed hint
  refresh earlier (80% of the EWMA), never extend the fixed TTL. A learned safe
  connection count may only lower the configured count. Remaining: the
  bounded header-necessity probe (B2) and the second-job header fixture tests
  are not wired yet; no URL, path, token, cookie or header value is stored.
- Windows CI: `.github/workflows/native-tests.yml` builds with `build.ps1`,
  runs the signed-CDN fixtures first, then the native Python suite and Node
  tests, and uploads logs/trace on failure.

## 20 December 2026 — IDM-style resume identity

- A failed resume probe is no longer reported as a changed source. The probe
  has a structured result and retries through the bounded connect loop
  (`kConnectAttempts`, 1/2/4 s backoff, Connecting/Send-GET phases). Expiry
  classes go to the existing single refresh; other failures end as
  `HTTP_RETRYABLE` "could not reach the source", not `INTEGRITY`.
- `http_parity::compare_saved_source` is the tiered decision: different known
  totals = hard change; equal validators (or the existing date-only rule) =
  same; any other equal-size difference = soft mismatch. A soft mismatch is
  resolved by sampling up to 4 segments x 64 KiB immediately before each
  committed cursor with a plain Range request (no If-Range). A match adopts
  the fresh validator; a byte mismatch keeps the old INTEGRITY message; an
  unverifiable sample reports "the source's version could not be verified".
  The old `s8_validator_represents_change` had only the resume-branch caller
  and was removed.
- Unstable validators: two probes in one session with the same total but
  different tags mark that host unstable. Such a host suppresses If-Range and
  uses a synthetic size validator for the transfer, so a matching 206 total is
  accepted without trusting the flapping tag. Session-only, in memory.
- If-Range today: synthetic validators were already never sent; a strong
  ETag/LM is sent for stable hosts. A 200 answer still goes through
  `assess_response` (one plain-range retry, then restart-zero), so it cannot
  splice a different representation into the partial.
- Diagnostics are path-free: `total_differs`, `validator_differs`,
  `sample_mismatch`, `sample_unverifiable`, `probe_failed` classes.
- Tests: new `tests/test_native_resume_identity.py` covers flapping tags
  across a hard kill/resume, real same-size change (sample mismatch, partial
  untouched), transient probe 429 then success, synthetic->real validator,
  range-ignoring unverifiable, and hard total change. The pure decision table
  is in `tests/test_native_http_parity.py`.
- The optional "trust size when the tag differs" setting was not added; the
  default remains strict. Parallel refresh-candidate probing (C3) remains.
- Verified: new identity tests 6/6, signed-CDN refresh/matrix, dynamic
  segments, transfer/fetch and resume checkpoint suites all pass; zig syntax
  check has no new warnings.

## 21 December 2026 - refusal context, stall clock and per-part retry (Phase A)

- `download_tuning::DownloadClock` is one relaxed-atomic monotonic clock per
  segmented run: `start_run()` at the start/resume, `on_data()` on every
  received chunk (not on committed bytes), `quiet_for_ms()` measured from the
  later of the run start and the last data, `stalled()` at `kStallMs`
  (15 s). All workers of a job share it through `DynamicPlan`.
- `download_tuning::classify_refusal` replaces status-only 403/410/401
  decisions with context: Retry-After always means busy; a refusal while the
  job is moving or another worker is reading means busy; only a stalled,
  reading-free refusal becomes expiry. A refusal on a job that never had a
  byte and is not browser-captured is `invalid_response` instead of a wasted
  refresh. 5xx/408/413/425/429 stay busy under a 5-minute no-data budget
  (`kBusyNoDataBudgetMs`). HLS/DASH segment 404/410 share the refusal rule.
- Per-part retry: 1, 2, 4, 8 then 10 s (`kRefusalBackoffStepsMs`) plus up to
  25% jitter (`kRefusalJitterPercent`), Retry-After honoured up to 5 minutes
  (`kRefusalRetryAfterCapSeconds`). A part resets its counters as soon as it
  receives data; while the job as a whole receives data, retries are not
  consumed. Waits poll Stop/Pause every 50 ms and show
  "Waiting (server busy) - retrying in N s" in the in-memory status overlay.
- Host pressure is fed from the same decision: a busy refusal is pressure, an
  expired one is not. 410/419/440/498 now share the 403 pressure class.
- The initial Connecting/Send-GET loop is unchanged; this only changes
  decisions once data has flowed or other workers are reading.
- Tests: pure matrix/jitter/clock cases in `tests/test_native_download_tuning.py`
  (M16); signed-CDN M13 (cap answered with 403 -> completes, no expiry, host
  step-down), M14 (all segment requests refused until the clock stalls ->
  expiry -> refresh), M15 (Retry-After is busy and honoured) in
  `tests/test_native_signed_cdn_matrix.py`.

## 21 December 2026 - Last-Modified identity and If-Range (Phase B)

- `http_parity::select_validator` now prefers a usable Last-Modified date over
  an ETag. An ETag is still recorded (and still used to confirm an in-flight
  range response) but it is no longer the cross-request identity. A synthetic
  `size:<total>` identity remains the last resort for captured jobs with no
  usable validator.
- `compare_saved_source` keeps equal values as "same", a different known
  total as a hard change and every other same-size difference (including
  ETag vs date) as a soft mismatch resolved by the existing byte sampling.
  `ignore_last_modified` still treats a date-only change as the same.
- The refresh path (`may_preserve_partial(..., etag_is_soft=true)`) keeps an
  ETag-described partial at the same size so the sampling check decides;
  every path that could splice bytes directly keeps the strict comparison.
- A legacy single-stream ETag row is resolved once before resuming: probe,
  sample the committed bytes immediately before the cursor with a plain Range,
  then adopt the fresh Last-Modified on a match (mismatch/unverifiable keeps
  the partial and reports INTEGRITY).
- If-Range carries the Last-Modified date for bounded range requests (it was
  already sent for a saved validator, never for synthetic identities, and is
  suppressed for hosts with unstable validators). A 200 answer to a bounded
  If-Range request in a segmented worker is never spliced: at most one
  resolution per run samples the saved bytes; equal bytes adopt the mirror's
  date and retry, different bytes fail INTEGRITY. A range-ignoring server
  still falls through to the existing restart policy (no persisted no-range
  flag exists yet).
- Tests: pure precedence/soft-keep cases in `tests/test_native_http_parity.py`;
  `tests/test_native_resume_identity.py` adds ETag-flap-with-stable-date (no
  sampling) and date-differs-same-bytes (sampling adopts).

## 21 December 2026 - gated mid-download refresh (Phase C)

- `download_tuning::RefreshGate` + `App` per-job map: the first refresh in a
  session is allowed; afterwards the job must have received MORE bytes than at
  the last refresh AND `kRefreshMinIntervalMs` (30 s) must have passed. A
  backwards clock never unlocks it. Entries are forgotten on completion and
  deletion (a restart starts with an empty map). `kMaxMidRunRefreshes` (8)
  bounds one run even when every check passes.
- A stalled refusal now ends the worker with a refresh request instead of a
  fatal error. `try_segmented` joins the workers, checks the gate, runs the
  existing `refresh_expired_link` (same origin evidence, page candidates),
  and re-enters itself so the normal resume probe validates the fresh link
  (same total, same Last-Modified when known, same byte sampling) and the
  transfer continues from the committed cursors. A refused gate or a failed
  refresh keeps the existing NEEDS_REFRESH error and refresh offer; a fresh
  link that is itself refused ends as the normal error, never a loop.
- Tests: gate table (progress required, interval, backwards clock) in
  `tests/test_native_download_tuning.py`; the signed-CDN stalled-refusal case
  now proves the mid-run refresh counter (M14).

## 21 December 2026 - stream resilience: query inheritance, segment Range, header order (Phase D)

- D4: `media_parity::resolve_url` (and the legacy wide helper in main.cpp)
  inherit the manifest query only for a child that stays on the manifest
  origin and has no query of its own. An absolute child, another origin, or
  the child's own query keeps its URL unchanged.
- D3: one `fetch_media_item` helper serves every assembly item. A segment
  requested from its start is fetched without a Range header (some CDNs
  reject any Range on segments); a Range refused with 403/404/410/416 is
  retried once from the start and the wanted slice is cut locally; a 200 that
  ignores Range, and any shorter body, is never used.
- D5: verified the pinned raw-request writer already emits Host first and
  keeps each captured header name's case (`pinned_probe::build_request`);
  the rest of the order is the map's alphabetical order. The WinHTTP branch's
  wire order/case is not app-controlled and is documented at the request
  build. No behaviour change was needed.
- Tests: `tests/test_native_media_parity.py` covers query inheritance and the
  range-needed rule; `tests/test_native_media_execution.py` keeps its key
  identity checks path-based now that a manifest token can be inherited;
  media live/live-session suites pass against the rebuilt exe.
- Deferred (reported, not silently dropped): D1 (persisting playlist text and
  AES-128 key bytes for single-use/expiring stream links, owner-only key ACL,
  popup indicator) and D2 (raising the extension playlist cap toward 1 MiB via
  chunked or gzip+base64 frames with an explicit length/hash). Both need a new
  extension<->native transfer protocol and durable key storage; the current
  128 KiB single-frame cap and 256 KiB host frame limit are unchanged.

## 21 December 2026 - F checks

- F2 verified, no behaviour change: the webRequest listener ignores
  non-2xx responses, RequestWatcher never returns a non-2xx record, and the
  per-tab capture list is cleared on loading/URL change, frame-0 commit and
  tab close. A source contract test now pins this.
- F1 verified as a gap: the media extension list is still hardcoded in
  `extension/background.js` (`MEDIA_EXT`); native sync pushes
  `allowed_extensions` and `blocked_sites`, not the media filters. Deferred.
- F3: the engine already has per-job limiting (`native_jobs.speed_limit`,
  `RateLimiter::set_job`, settable from the job context menu); a control in the
  progress window is UI-parity work and was deferred.
- F4: not implemented. The smooth-transfer trace baseline it requires is not
  part of this checkout; current traces show idle workers mostly during
  refusals/stalls, which is not evidence for tail racing.

## 21 December 2026 - full-suite follow-up

- First full local run (684 tests): 678 passed, 6 failed. Each is fixed and
  was re-run individually:
  - M7 (ignored Range): the legacy ETag pre-resume sample now runs only for a
    206 probe. A 200 means the server ignored Range, so the existing
    restart-from-zero policy applies instead of an INTEGRITY error.
  - `test_refresh_re_resolves_the_durable_url_once`: the forward declaration of
    `refresh_expired_link` uses a trailing return type so the source-layout
    test stays anchored on the definition.
  - `test_fixture_only_is_not_wired`: the parity gate's media evidence now
    explicitly lists planner-API references (it used to rely on the first
    four `media_parity::` matches in the file).
  - `test_header_with_zig` (SegmentBase): expected child URLs include the
    inherited manifest query (D4).
  - `test_status_mapping_and_resume_rules`: expected validator is now the
    Last-Modified date, not the ETag (B1).
  - `test_failure_classification_reuses_http_parity_and_transfer_outcome`: an
    unrelated A1 comment in the inspected source range was reworded (it
    contained the test's forbidden phrase "response body").

## 21 December 2026 - smart refresh offers, restart swap, rename, evidence

- **One wait at a time.** A Refresh Address request is refused while another
  wait is active: the notice names the active download and can raise its
  topmost waiting window. The failure dialog shows the same notice instead of
  a second Yes offer. The token is in memory only and is released on accept,
  cancel, window close, timeout, redownload, job deletion and target
  completion.
- **Classification.** Every capture offered to a wait is probed once on a
  worker through the normal pinned/validated transfer path using the
  capture's own headers, then classified by `native/refresh_offer.h`:
  `same_resource`, `name_differs`, `size_differs` or a bounded error reason
  (`extension_differs` with a small alias table, `media_class_differs`,
  `html_response`, `too_small`, `kind_differs`, `size_unknown`,
  `probe_failed`). Thresholds are named in `download_tuning.h`.
- **Outcomes.** `same_resource` adopts silently and keeps progress;
  `name_differs` keeps progress and asks whether to rename (No keeps the old
  name, the link is still adopted); `size_differs` explains that progress
  cannot be reused and, on Yes, deletes the old partial and replaces the job;
  errors keep waiting and release the capture to its normal File Info/start
  flow exactly once.
- **Restart swap.** The replacement is committed before the old job/partial
  are removed. A settings journal (old id, new id, phase) is finished at the
  next startup when the replacement exists and dropped when it does not, so a
  crash leaves exactly one usable job and no orphaned partial identity.
- **Rename and evidence.** Renaming changes display name and final target but
  never the per-job partial identity. Adoption copies the capture's origin
  headers/cookies, clears the old signed hint, resets the refresh gate and the
  host validator/no-range memory, and takes over the capture id so later
  captures of that link find the job.
- **Part 6 (duplicate notice)** was not implemented (optional).
- Tests: pure `refresh_offer`/`refresh_swap` table and thresholds; loopback
  `--ui-test` end-to-end cases for rename Yes/No, size restart Yes/No,
  extension mismatch, HTML response, refused probe, single-wait refusal,
  silent evidence adoption and journal recovery. UI tests place the window on
  the second monitor when one exists.
