# Native MyDM prototype

An **experimental, separate** C++/Win32 implementation aimed at a small idle
working set. It does not replace the installed 1.0.2 Beta application.

## Native preview milestones

- Native Win32 toolbar, file-type/status sidebar, task table, details and status
  panels, a bundled MyDM icon and open-file, open-folder and record-only
  removal actions. Existing
  Python jobs remain read-only in every view. The task table shows progress,
  current transfer rate and estimated time left. Add URL opens a separate
  manual Add URL dialog modeled on the Python dialog, with an asynchronous
  probe for Content-Disposition, redirected URL, MIME type, file signature
  and size. It suggests an editable filename and offers source-page Referer,
  per-job threads (1–32), queue, and speed limit; a failed probe leaves the
  filename editable. The manual Add URL dialog starts the new job. Additional
  jobs queue on disk, and Start/Stop queue controls how many run at once.
  Stop pauses only the selected download while the other workers keep going;
   Stop all ends every active transfer. Options > Advanced selects 1–8
   parallel files (default 3). Window size and position are remembered
   across restarts. Ctrl+F and F3 walk matches in the displayed rows.
   A restart does not silently start queued jobs. The global and per-job
   speed limits use token buckets (unlimited by default, an 8 MiB burst
   ceiling and 256 KiB minimum capacity). Named queues have independent
   active-job limits and running states; newly created queues remain stopped
   until explicitly started. The split Start/Stop buttons target one queue.
   Column headers sort the seven-column list and the sidebar filters by
   stored category. Finished files are routed into the
  same default folders (Video, Music, Compressed, Programs, Documents, Images);
  custom `categories` JSON rules in native settings override them. Proxy,
  manual user-agent and partial download directory settings are honoured.
  A notification-area icon offers Restore/Exit (double-click
  restores); Files that finish while the preview is open raise a completion
  balloon. Already-finished jobs are not announced again on launch, and
   Downloads > Completion notifications can be turned off (persisted). Closing
   hides to the tray when registration succeeded; otherwise it exits so the
   window cannot become inaccessible.
- Native download worker (no Python runtime). For eligible HTTP(S) files
  (at least 512 KiB, a strong
  ETag or Last-Modified validator, and verified byte ranges), up to four
  native threads download disjoint ranges in parallel. Other files keep the
  single-stream path.
- Downloads created here persist in `%LOCALAPPDATA%\MyDM\native-preview.sqlite3`
   with per-segment checkpoints and can be paused/resumed after a restart.
   Manual creation explicitly permits LAN downloads. Browser captures and
   browser-supplied replacement URLs remain public-only. Older jobs with
   no origin and no capture ID migrate as `unknown`, also public-only.
  Checkpoints are written only after flushing bytes. The server version is
  checked before resuming segmented files (including fully checkpointed ones);
  a changed version leaves the partial file untouched and marks the job as
  errored. A refreshed signed link preserves old bytes only when its validator
  and known size match; otherwise it discards the native partial and resets
  segment checkpoints before retrying. If the partial file disappears or
  changes size, all segment offsets are reset. Single-stream resume requires a
  known total size, a saved strong ETag or Last-Modified date, and a partial
  whose length equals the saved checkpoint exactly; otherwise the old bytes
  are discarded only after the server returns a full response. A reset that
  cannot be persisted keeps the old file and cursors.
- Existing Python download records are shown **read-only** from
  `%APPDATA%\MyDM\downloads.sqlite3`. The GUI never writes them; only the
  explicit `--migrate-python-config` command copies them (see below), and it
  never modifies the source database or config. Do not use it as a replacement
  for active Python downloads.
- An **opt-in** native messaging host (`--native-host`, or the manifest-path
  launch shape) persists simple GET captures before acknowledging them,
  deduplicates by capture ID, and replays allowlisted request headers plus the
  dedicated `cookies` field and referer. `accept-encoding` is deliberately not
  replayed because WinHTTP would store compressed bytes; Cookie and
  Authorization headers are ignored in favour of the dedicated cookies field.
  It also accepts HEAD/POST captures, `finalUrl`/`capture_id` aliases, and the
   batch, globalSpeed, queues, control, status and config actions. `sync`
   returns the real policy from native settings — `enabled` follows the
   persisted `show_file_info` setting and the allowed/blocked lists are the
   stored settings tokenized like Python's `_sync_payload`.
   Stream manifests on the direct enqueue path and unsupported methods are
   rejected, and the host registers under `com.mydm.preview.host` only
  when you run `native\register-preview-host.ps1 -ExtensionId <id>`. The
   installed extension continues to use `com.mydm.host`. Add `-ManifestOnly`
   to write and validate the manifest without touching the registry.
   Host size/stream probes send no captured Referer, resolve once per hop,
   validate every answer, and dial the validated IP with the original
   hostname as SNI/Host (`pinned_probe.h`); proxied probe configurations are
   refused explicitly. The `fileInfo` action persists an `awaiting`
   placeholder row before acking (never blocking on a dialog); the GUI polls
    the DB and shows the File Info dialog on the UI thread. Production
    direct single-stream/segmented downloads and segment eligibility/reprobe
    GETs use per-hop IP-pinned sockets with original Host/SNI/TLS identity; direct media,
    link-preview and grabber requests also use pinned hops
    (`pinned_hop_fetch.h` for the last two), so `main.cpp` has no hostname
    `WinHttpConnect` left. `download_redirect.h`'s legacy unpinned hostname
    branch is quarantined behind the compile-time test macro
    `MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY`: a production build
    compiles it out and rejects `pinned_transport=false` as
    `unpinned_transport_not_permitted`. Full download DNS pinning still
    remains a replacement blocker on the unproven runtime matrix (pinned
    proxy CONNECT, installed-switch security proof); IPv6 loopback HTTP and
    HTTPS (SNI/Host preserved, IP-SAN certificate) now have isolated
    `pinned_probe.h` fixtures and the capture policy compares IPv6 literals
    binary-equivalently. Each attempt checks the Windows route. Explicitly
    manual jobs can use a supported static HTTP proxy (forward HTTP or
    CONNECT by name for HTTPS). The proxy chooses the origin address, so
    captured and unknown-origin jobs refuse this route. Effective PAC/WPAD,
    matched/ambiguous bypass rules and indeterminate routes fail closed.
- This remains a preview, not full UI or engine parity: some media formats,
  browser-capture cases and update/rollback behavior remain unverified.
  Do not switch the installed app or extension to this preview.

### Engine parity work in progress

The standalone `http_parity.h`, `media_parity.h`, `queue_parity.h`,
`queue_persistence.h`, `capture_parity.h`, `link_parity.h`, and
`update_parity.h` have fixture tests. Parts of the HTTP, capture normalization,
and filename/link-refresh policies are connected to the preview engine.
Single-stream downloads reject unsolicited partial responses and restart from
zero when a saved validator is untrustworthy. Selected-job Start now queues
only the selected job and admits it through the global/per-queue file limits
without starting a stopped queue's other jobs; it leaves the queue's persisted
running flag unchanged and stores the one-job override in the job row.

Queue state is now persisted: `queue_position`/`resume_override` on jobs and
`enabled`/`manual_stopped`/`schedule_last_fired_key`/
`schedule_auto_running` on queues are migrated additively, queued jobs start
in persisted position order, and the queue toggle records manual-stop state
in one transaction (including pausing queued members on manual stop).
Schedule plans are claimed in `advance_queue` through
`schedule_persistence`: a due once/daily schedule auto-starts its queue and
consumes its fire key transactionally (no refire after restart), a schedule
stop only ever stops a schedule-auto-started queue, and manual stops block
auto-starts. Manually started queues are still window-gated by
`schedule_active()`.

`run_media_job` now executes a `media_parity::build_assembly_plan`: segments
and init/map items are fetched and decrypted per item (key rotation supported,
key cached per URI) and merged strictly in assembly order. Live HLS playlists
are driven through a `LiveSession` reload loop (append-only segments, init
 de-duplication, poll delays, completion only on `#EXT-X-ENDLIST`).
Dynamic DASH is driven through an analogous `DashLiveSession`
reload loop (completion only on a static snapshot). Multi-period and
separate audio/video DASH, plus DRM-protected streams, are still refused;
supported transport streams can be remuxed with ffmpeg when available.
Python dict-shaped
`categories` settings are converted to the native array shape on load and
persisted back. Host probes are pinned (`pinned_probe.h`): one resolution per
hop, every answer validated with `capture_parity`, dial to the validated IP
with original SNI/Host, manual redirect hops re-validated and re-pinned,
certificate failures fail closed, and a configured proxy refuses the pinned
probe path instead of falling back. Segmented and single-stream downloads go
through `download_redirect.h`: automatic redirects are disabled, redirect
targets are checkpointed, reprobed and assessed (preserve vs restart-from-
zero), a `ResetBarrier` quiesces peer segment workers before any
truncate/reset, and a worker whose snapshot was reset reloads segment/row
state before checkpointing anything. Direct eligibility and media requests
use `download_pinned_hop.h`; link preview and grabber use its redirect wrapper
`pinned_hop_fetch.h`. Full download DNS pinning remains a replacement blocker
for pinned proxy CONNECT and installed-switch proof. Run
`python native\parity_gate.py` for the current blocking-gate inventory
(it exits non-zero while replacement blockers remain).

The executable uses the operating system's `winsqlite3.dll`; it does not ship
Python or a third-party UI framework. This is an incremental compatibility
  prototype, **not** a feature-complete rewrite.
The task table updates changed cells without deleting/recreating every row on
each timer tick. The preview still does not reproduce every Python dialog,
menu action, toolbar customization or browser-capture prompt.

## Build

Run `powershell -File native\build.ps1` from the MyDM project root with Zig
installed (`zig c++` and `zig rc` provide the C++ compiler, resource compiler
and Windows headers). The
result is `native\out\MyDMNative.exe`. The build does not change the release
ZIP, the installer, or `C:\Program Files\MyDM`.
If that preview executable is running, use
`native\build.ps1 -OutputPath <separate-exe-path>` rather than replacing the
running file; set `MYDM_NATIVE_TEST_EXE` to the separate executable for the
native test suite. The normal build ignores `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS`.
Positive browser-capture loopback fixtures build a separate, temporary
`MyDMNative-PrivateHostFixtures.exe` with `-PrivateHostFixtures`; do not
distribute or register this test executable.

The build runs a non-GUI SQLite persistence smoke check with `--self-test`.
Run `python -m unittest discover -s tests -t . -p test_native.py -v` to exercise
HTTP GET, parallel range downloads, validated partial resume, safe restart,
fallback, read-only legacy state access, the opt-in native host, and isolated
live Win32 UI/queue smoke tests against local fixtures.
For an isolated idle-memory comparison, run
`python native\benchmark.py --python-exe "C:\Program Files\MyDM\MyDM.exe"`.
Both processes get disposable empty profile directories; the real database is
not opened by the benchmark.
The preview does far less work at idle than the full Python release, so this
comparison is a baseline, not a feature-parity performance claim.

## Replacement gate

Keep the Python release as the default until the native app can pass parity
tests for the existing job/segment schema, resumable multi-part downloads,
queue scheduling, browser capture acknowledgements, and update/rollback.
Only then compare idle private bytes, working set, CPU wakeups and installed
size under the same workload, and consider switching the installer.

### Remaining parity work

- Browser capture: safe headers, cookies, referer, deduplication and
  persist-before-acknowledge are covered, along with batch/control/config,
  probe, file-info and stream-size actions. `sync` returns the real policy
  (`enabled` from `show_file_info`, allowed/blocked lists from settings);
  the host is still opt-in only. The `fileInfo` action persists an `awaiting`
  placeholder (description/source/category/created_at columns) before acking
  and the GUI resolves it through the File Info dialog (start this job only /
  later paused / cancel deletes). Capture probes are IP-pinned with original
  SNI/Host and fail closed on certificate errors or a configured proxy.
  The installed extension keeps using `com.mydm.host`.
- Scheduling: named queues, per-queue active limits, per-queue retry limits,
  global/per-job token bucket caps, extension-based category routing, per-host
  connection limits (`host_threads` JSON setting or Downloads > Per-host
  connection limits...) and time-based queue schedules (once start/stop times
  or daily windows with weekdays), edited in the Scheduler dialog
  (Downloads > Scheduler… or the toolbar Scheduler button; the raw-JSON
  schedule prompt is gone) and the Queues manager (Downloads > Queues…:
  create/rename/remove queues, limits and retries, with jobs moved or left
  paused on removal). A schedule
  only ever pauses a queue the user started; it never auto-starts one.
- Engine: each queue has a `max_retries` setting (Downloads > Queues menu)
  and failures requeue with 30/60/120/240 second backoff, capped at five
  minutes. HLS (master/media playlists, init segments, byte ranges, AES-128
  via BCrypt) and DASH (SegmentURL lists and SegmentTemplate with timelines)
  download to a merged .ts/.mp4, followed by an ffmpeg remux of .ts output
  when ffmpeg is configured (`ffmpeg_path` setting) or found on PATH
  (argv-array execution, DRM manifests refused up front, .ts kept on any
  remux failure). Expired signed
  links refresh automatically from the captured Referer page. The Grabber
  (Downloads > Grabber) scans pages to a depth of 0-2 with a Max files
  limit (default 200), Stop, projects (Save/Delete, auto-saved on add when
  named; persisted as `grabber_projects_v1`), a `Grabber projects` sidebar
  group whose children reopen the grabber prefilled, and Use/Type/Category/
  Found-on result columns.
- Settings/UI: the Options dialog (Downloads > Options… / toolbar button)
  persists and re-applies proxy, manual user agent, download/temp folders,
  threads, limiter, theme, categories, file-type lists, prompt flags and
  site-login rows (DPAPI-protected working entries tracked by row until OK).
  Advanced holds native-only settings, including the empty-chunk-folder
  preference. Sorting,
  column visibility and persisted column order, minimize-to-tray with tray
  Restore/Exit, and the always-on-top completion window (balloon while
  hidden to tray) are in. The list is multi-select (Delete / Return /
  Ctrl-A / Esc / Ctrl-M), Find Next is F3, double-click action is a persisted
  setting, and Redownload / Move-Rename / manual Refresh-address are wired.
  Batch download (Tasks > Add batch download... / ...from clipboard), the
  drop-target mini-window plus drag-and-drop of text/.url/.txt onto the
  main window, Export/Import jobs (Tasks submenus, text and MyDM JSON),
  the full File Properties dialog (description persisted on close, Move
  button moves/renames, source link opens), per-job progress windows
  (progress_view normal/minimized/none), Customize columns, Toolbar
  customization with the Large/Small/Default size trio, the Categories
  editor (View > Categories...), Help topics, and the ui_font chooser/reset
  are wired (stage L). Site logins are DPAPI-protected
  (`site_logins_v1`, credential_store.h) and injected as Basic auth after
  replayed capture headers; completion/error sounds play on status
  transitions (wave-1 `sound_completed`/`sound_error` keys first, the
  Python `sounds` JSON as fallback), and finished files get a SHA-256
  `checksum_result` stamp shown by the completion popup's display-only
    Verify checksum button. Stage AP pins direct single-stream/segmented
    transfer, segment-eligibility/reprobe, media, link-preview and grabber
    connections. Download DNS pinning remains a replacement blocker until the
    remaining runtime matrix (pinned proxy CONNECT, installed-switch
    security proof) is addressed; IPv6 loopback transport is covered by
    isolated probe fixtures (see native/RUNTIME_SECURITY_MATRIX.md).
- Legacy compatibility is verified against real-format Python databases read
  only, and `--migrate-python-config <config.json> [--python-downloads
  <db>] [--dry-run]` imports a Python profile append-only/idempotently in one
  transaction (dry run and failures change nothing). Python `bytes_downloaded`
  is never treated as a native checkpoint, even when the file length matches:
  the first bytes may be non-contiguous chunks. Imported jobs keep the Python
  files untouched and resume in their own `.mydm-native-<id>` work files;
  only a completed row keeps its byte count as history.
  Help > Check for updates... runs the updater service (feed offer dialog,
  staged download, hash verification, zip extraction, exe/db backups) and
  launches `MyDMDetachedUpdater.exe` elevated to finish the install after
  exit; update/rollback and installer behavior are still untested against
  a signed production feed before any opt-in switch.
