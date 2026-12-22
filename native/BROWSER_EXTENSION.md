# MyDM browser extension (Chromium / Edge)

This document describes the **present** packaged Chromium/Edge extension in
`extension/` and what its UI and host interface do and do not claim. It is
linked from [`README.md`](../README.md) and [`native/README.md`](README.md).

Historical audits and plans in this repository are **historical evidence**, not
rewritten by this document: [`CAPTURE_PINNING_SPIKE.md`](CAPTURE_PINNING_SPIKE.md),
[`PARITY_GATE.md`](PARITY_GATE.md) and
[`RUNTIME_SECURITY_MATRIX.md`](RUNTIME_SECURITY_MATRIX.md). Open UI work is
tracked in [`UI_PARITY.md`](UI_PARITY.md), which is the open-items list, not
historical evidence. Where the historical documents show an
older extension UI (a "desktop app is running" status, an "Open app" HTTP
link, full URLs in the recent list, or manifest byte counts treated as media
sizes), treat that as historical. This file describes the current behavior.

## What is installed

- The packaged extension source is `extension/` (Manifest V3, service worker
  `extension/background.js`, popup `extension/popup.html` / `popup.js`,
  content script `extension/content.js`, bulk picker `extension/bulk.html` /
  `bulk.js`). Native setup copies it into the install tree as `extension\`
  (default `%ProgramFiles%\MyDM\extension\`). Native packaging
  (`native/release.ps1`, not run in this milestone) rewrites the installed
  `manifest.json` with the public `key`, display name `MyDM Beta Integration`
  / short_name `MyDM`, and rewrites the worker's two native-only constants.
  The repository `extension/` folder is source, not a directly loadable
  packaged copy (see staging below).
- It is a **true native-only packaged extension**: the packaged worker talks to
  the native messaging host and never falls back to the legacy Python HTTP
  service. The legacy Python extension (separate source, not this package)
  keeps its HTTP fallback.
- Native messaging host name: `com.mydm.host`.
- Installed Edge/Chromium extension ID: `iomlkcbnpnamjpadiibpdkkkbfokcell`
  (from the bundled extension key). The host manifest also allows the original
  ID `nihibmlkjbinhokgdnchoennmdihbije`. Firefox is a separate temporary add-on
  and is out of scope here.
- Setup's browser option registers the **host**, not the extension. Only the
  extension UI is changed in this milestone: **no native app rebuild, no
  installer rebuild/run, no reinstall and no modification of the installed
  copy under Program Files** (nor of `native/` build scripts or
  `release.ps1`).
- The repository's `extension/` folder is source, not a loadable packaged
  copy. Its `manifest.json` has no `key`, so loading it directly gives an
  unkeyed/unauthorized local extension ID that `com.mydm.host` refuses. Its
  `background.js` also has `NATIVE_PREVIEW = chrome.runtime.getManifest()
  .short_name === 'MyDM Native'` (false for the repo manifest's `short_name`
  `MyDM`). The false branch selects the production host name
  `com.mydm.host` (the preview host `com.mydm.preview.host` is taken only
  when `NATIVE_PREVIEW` is true), but because `NATIVE_PREVIEW` is false the
  repo worker still permits the legacy HTTP fallback when native messaging
  fails. Do not load the repo folder directly for host
  testing and do not copy the repo `manifest.json` over the packaged one.
- Extension-only staging against the already-installed `com.mydm.host`
  (no native build, no installer, no Program Files edits):
  1. Make a writable copy of the **installed packaged extension** directory
     (`%ProgramFiles%\MyDM\extension`) to a staging folder outside Program
     Files. The copy keeps the installed `manifest.json` with its public
     `key` (packaged ID `iomlkcbnpnamjpadiibpdkkkbfokcell`), the display
     name `MyDM Beta Integration` / short_name `MyDM`, and its production
     `background.js`. For example:
     ```powershell
     # Fresh, uniquely named staging root: never delete/reuse a fixed
     # folder that might already contain user files.
     $stageRoot = Join-Path $env:LOCALAPPDATA ('Temp\mydm-ext-staging-' + [guid]::NewGuid().ToString('N'))
     $stage = Join-Path $stageRoot 'extension'
     New-Item -ItemType Directory -Path $stage -Force | Out-Null
     Copy-Item -Path 'C:\Program Files\MyDM\extension\*' -Destination $stage -Recurse -Force
     ```
     Do not modify the installed folder. There is deliberately no
     recursive delete of a preexisting target in this procedure; when
     finished, optionally remove only the exact `$stageRoot` created
     above after verifying its uniquely named path is the one this
     procedure created.
  2. Overlay **all changed extension JS/UI assets** for this milestone
     from the working `extension/` folder into the staging folder:
     `background.js`, `request-watcher.js`, `hls-hook.js`, `content.js`,
     `bulk.js`, `popup.js` and `popup.html`. The worker files are part of
     this change set and must be staged — leaving the installed copies in
     place would smoke-test the old worker, not these fixes.
     Never overlay the repo `manifest.json` (step 3 validates the packaged
     key instead) and do not overlay untouched files.
  3. Validate the staged worker/manifest, and if `background.js` was overlaid
     from the repo, apply the same two exact substitutions `release.ps1`
     applies to the staged copy's `background.js` (never to the installed
     copy, the repo source or `release.ps1`):
     - `const NATIVE_PREVIEW = chrome.runtime.getManifest().short_name === 'MyDM Native';`
       becomes `const NATIVE_PREVIEW = true; /* native-only production package */`
     - `const HOST_NAME = NATIVE_PREVIEW ? 'com.mydm.preview.host' : 'com.mydm.host';`
       becomes `const HOST_NAME = 'com.mydm.host';`
     A staging copy made from the installed package already has those two
     production lines; validate either way:
     ```powershell
     $bg = Get-Content -LiteralPath (Join-Path $stage 'background.js') -Raw
     if (-not $bg.Contains("const NATIVE_PREVIEW = true;") -or
         -not $bg.Contains("const HOST_NAME = 'com.mydm.host';") -or
         $bg.Contains("com.mydm.preview.host") -or
         $bg.Contains("short_name === 'MyDM Native'")) { throw 'Staged worker is not native-only' }
     $m = Get-Content -LiteralPath (Join-Path $stage 'manifest.json') -Raw | ConvertFrom-Json
     if (-not $m.key -or $m.name -ne 'MyDM Beta Integration') { throw 'Staged manifest lost the packaged key' }
     ```
     The staged `key` must still match the installed `manifest.json`'s `key`.
  4. Open a **separate/disposable Edge profile**, not the normal profile that
     already has the installed `iomlkcbnpnamjpadiibpdkkkbfokcell` extension
     loaded (same-ID copies in one profile collide with or disable each
     other). For example launch Edge with
     `--user-data-dir="%LOCALAPPDATA%\Temp\mydm-edge-staging-profile"`, then
     open `edge://extensions`, enable **Developer mode**, and use
     **Load unpacked** to select the staging folder. If a staged copy is
     already loaded in that disposable profile, use its **Reload** button
     after updating files.
     Do not click "Pack", "Update", run setup or run any native/installer/
     release script.
  5. Open the popup. The already-installed, per-user registered
     `com.mydm.host` is used as-is; that registration allows the packaged ID
     `iomlkcbnpnamjpadiibpdkkkbfokcell`, which the staged copy keeps through
     the copied `key`, so no host re-registration or reinstall is needed. The
     installed extension in the install tree is never touched. When finished,
     delete the disposable profile, and remove the staging folder only after verifying `$stageRoot` is the exact uniquely named folder created in
     step 1.
- **Live verification status:** the staging procedure above is documented
  only; it has not yet been run in a live Edge profile against the installed
  host. That live check is pending (Savant/owner). Automated tests cover the
  popup VM harness and static source/doc checks only, so do not cite this
  document as evidence that Edge loaded the staged copy or that native
  messaging succeeded in a live browser yet.

## Popup and UI contract

- Status text and ARIA live region report the **native messaging host**
  connection: `Native messaging host connected` / `Native messaging host not
  connected`. "Connected" means the host answered `status`/`sync`; it does
  **not** mean the MyDM desktop window is running. The desktop window is
  separate. The popup shows the host queue counts returned by the host.
- There is no HTTP status link and no "Open app" control. The native messaging
  protocol has no launch or focus command for the desktop app, so the popup
  cannot open the desktop window and does not claim to. Open MyDM desktop
  manually (Start menu / shortcut).
- Adding the current page reports `Added to MyDM queue` only when the host
  accepted it. If the host answered but did not accept the page, the popup
  says `MyDM host rejected the request`; if the host is missing/disconnected
  or the send throws, it says `Native messaging host not connected or
  unavailable`. Raw worker/host error strings are never shown. On the
  packaged path a generic host `ok` without a persisted-job ack is treated
  as not accepted, never as queued. Queueing can
  persist a row while the desktop window is closed.

### Recent captures

`chrome.storage.local.recentCaptures` is a bounded ring owned by the worker.
The current worker emits:

```
{ url, filename, ok, time, size, sizeKind }
```

- `url`, `filename`, `ok`, `time` are the original summary fields. The popup
  never renders `url`, its path/query or a title attribute.
- **Storage privacy:** the worker retains only the scheme+host origin of
  `url` (`https://host/`): paths, queries and fragments — which can carry
  signed tokens — are discarded before storage. Stored filenames are
  reduced to a bare basename with any query/fragment suffix and control
  characters stripped, so neither field keeps token-bearing URL text.
  The rendered popup view is likewise privacy-safe by construction (base
  filename or hostname only, fixed labels, no URL in the DOM).
- `size` is a positive byte count when known (otherwise absent or 0).
- `sizeKind` is one of `EXACT`, `AVERAGE`, `PEAK`, `UNKNOWN`.
- Manifest candidates are identified by URL suffix **or** MIME type
  (`application/vnd.apple.mpegurl`, `application/dash+xml`), so an
  extensionless playlist is never sent to direct-media probing and never
  receives a complete-media `fileSize`/label from a probed byte count.
- The popup renders at most five newest entries using only the base filename
  (or, if absent, the hostname for http/https URLs), `ok`/`failed`, time, and
  size with its kind: `12.34 MB (exact)`, `~12.34 MB (average)`,
  `~12.34 MB (peak)`, or `12.34 MB (size type unknown)`. A missing or
  non-positive size is omitted. Entries without `sizeKind` are shown as size
  type unknown, never as exact. No URL path, query string, title attribute,
  header, cookie or body is placed in the popup DOM.
- The worker records `size`/`sizeKind` on the ring only when the capture
  carries a valid size (see Size rules); the popup tolerates their absence.
  This ring record is separate from whether the installed native build
  persists sizes on its queue rows (see limits below).

### Recent skips

`chrome.storage.local.recentSkips` is a bounded ring of
`{ reason, time }`. The popup renders only fixed labels for recognized reason
codes (`MANIFEST`, `MANIFEST_UNSUPPORTED`, `STREAM_MANIFEST`, `HLS_MANIFEST`,
`DASH_MANIFEST`, `SEGMENT`, `STREAM_SEGMENT`, `HLS_SEGMENT`, `DASH_SEGMENT`,
`RANGE`, `PARTIAL`, `BLOB`, `EMPTY`, `UNSUPPORTED`, `DISABLED`, `BLOCKED`,
`NO_EVIDENCE`, `NO_OBSERVED_REQUEST`, `NOT_OBSERVED`, `UNOBSERVED`, `NON_GET`,
`HTTP_ERROR`, `TOO_LARGE`, `PRIVATE_HOST`). Any other value renders as
`Skipped (reason not shown)`; the raw reason string is never echoed, so a URL
or token cannot leak through this ring.

## Size rules

The rules port the legacy Python StreamSize model
(`old-python-build/core/linkrefresh.py::estimate_stream_sizes`, where kinds
are `EXACT`, `AVERAGE`, `PEAK` or `UNKNOWN`):

- **Direct media** discovered in the page (media elements, player URLs,
  network-observed media) is still probed directly through the host
  (`probeSizes`). A positive probed byte count is a known size; its kind is
  `EXACT` unless the host supplies `sizeKinds`. Manifests (by URL suffix or
  playlist MIME, including extensionless playlists) and segments are never
  sent to direct-media probing.
- **Manifests** (`.m3u8`/`.mpd` or a playlist MIME such as
  `application/vnd.apple.mpegurl` / `application/dash+xml`) use the host
  `streamSizes` action. Each returned item has a label, size and kind:
  `EXACT` for exact byte ranges, `AVERAGE` for an `AVERAGE-BANDWIDTH`
  estimate, `PEAK` for a peak-bandwidth estimate, `UNKNOWN` otherwise. The
  requested manifest URL is never given a rendition's byte count; if the host
  echoes the manifest itself as an item (for example a single media
  playlist), it is ignored for size and rendition metadata. Segments and
  manifest candidates (suffix or MIME) are never treated as complete media
  files and never carry a `fileSize`.
- `showFileInfo` messages carry `fileSize` (positive bytes) and `sizeKind`
  together only when a known size exists for a non-segment URL.
- `downloadAll` / bulk items carry `size`, `fileSize` and `sizeKind` only when
  a known size exists, with the same kind semantics.
- Display formatting preserves the distinction: exact sizes have no prefix,
  `AVERAGE`/`PEAK` are shown with `~` and their kind, and `UNKNOWN` sizes are
  labelled as an unknown size type. A size of zero/unknown is omitted rather
  than shown as `0 B`.
- Observed-response header sizes (worker/request watcher, header names
  matched case-insensitively) follow the same rule: a `206` response is
  exact only with a well-formed `Content-Range: bytes start-end/total`
  whose total covers the range, and its `Content-Length` alone is never
  treated as the full size. A compressed response's `Content-Length` is
  the wire size, not the decoded file size, so it is not marked exact
  unless a reliable browser-reported total exists.

### Bulk picker

- The picker scans links/media on the active page on user action only.
- Resource Timing byte counts (`decodedBodySize` / `encodedBodySize`) are
  carried as page hints: shown as `~N (page hint)` and sent with
  `sizeKind: 'UNKNOWN'`. They are not a verified complete file size.
- Streaming playlist links (`.m3u8`/`.mpd`) are tagged `stream manifest` and
  sent as links only. The results note says MyDM does not download them as
  complete streams from the picker; nothing in the UI claims streaming
  capture.
- Results are based on the host's per-item reply: `MyDM host accepted X of N
  file(s)`, with failed counts, unconfirmed items when the reply is shorter
  than the batch, and short sanitized failure reasons (URLs replaced by
  `[link]`). Missing/unaccepted replies state that nothing was added and the
  host may not be connected.
- The packaged worker does not use the native `batch` action: the installed
  host returns only an unindexed `items` array for it, and one frame with
  up to 200 DTOs (cookies/headers included) can exceed the host's 256 KiB
  framed-input limit. Packaged bulk/manual enqueue therefore goes item by
  item (bounded concurrency, unique capture IDs), and a packaged enqueue
  counts as accepted only when the host ack proves a persisted job (job ID
  present); a generic `ok` is reported as not accepted. The legacy repo
  build keeps its historical batch/HTTP-compatible replies.

## File Info reply (workaround)

The native `fileInfo` action persists an `awaiting` placeholder row before
acknowledging, and the GUI may later show the File Info dialog. The
acknowledgement is **not proof the dialog opened**: if the desktop window is
closed, the row simply stays waiting until a GUI resolves it (never
auto-started, never silently deleted). The packaged extension therefore uses
neutral request/accepted wording on every `showFileInfo` reply: an `ok` reply
shows `Request accepted by MyDM host`; failure shows `MyDM host did not accept
the request`. It never says the File Info dialog was opened (the old
`Opened Download File Info` / `download_persisted` branching was removed),
never says the desktop app was launched, and never claims a GUI is visible.
`downloadAll` replies likewise show `MyDM host accepted N file(s)` on `ok`
and `MyDM host did not accept the request` otherwise.

## Capture evidence and fallback rules

- Automatic takeover correlates **observed GET request evidence** (a real
  observed GET request/response recorded by the request watcher) with the
  browser download decision. Without that evidence the capture is not
  reported or enqueued as observed; it may be recorded in `recentSkips`.
- Explicit UI actions (popup "Add current page", context menu, content-script
  buttons, bulk picker) are explicit **manual, unobserved** requests. They are
  marked as such and never acquire observed evidence.
- There is **no unobserved fallback**: when observed evidence is missing, the
  extension does not silently enqueue the request as if it had been observed.
  There is likewise no HTTP fallback in the packaged worker: when the native
  host is unavailable, UI actions fail and report the host as not connected.
- **Browser captures are public-literal only.** The extension refuses
  loopback/localhost names, RFC1918 and other non-public IP literals
  (including IPv6 unique-local/link-local and IPv4-embedded forms) and
  single-label/local suffix hosts on every browser capture path —
  automatic takeover (the browser download is left alone), manual popup /
  context-menu / content-script enqueue, bulk items, `showFileInfo`, the
  HLS bridge, and `probeSizes`/`streamSizes` requests. Host names are
  **not resolved in the worker** (no DNS), so a public name that resolves
  to a private address, or a redirect to one, can only be stopped by the
  native host's resolution/pinning/redirect enforcement, which remains
  required. Adding a LAN URL manually inside the desktop app is a
  separate, unaffected path; only browser-originated captures are
  restricted.

## Sensitive data retention

- The popup renders only filename/hostname, ok/failed, size and time from
  `recentCaptures`; the UI adds no headers, cookies or bodies. The worker
  ring stores only the URL origin and a sanitized bare filename (see
  Storage privacy above); it does not retain signed paths/queries.
- `recentSkips` keeps only `{reason, time}`; the popup whitelists reason
  labels.
- Content-script state is bounded in page memory: at most 200 media
  candidates (url/title/mime/element) and a size map of url -> positive
  bytes/kind. Response bodies and headers are not retained. The experimental
  HLS bridge relays only small `#EXTM3U` playlist bodies to the worker and is
  off by default.
- The bulk picker sends the selected URLs, short labels and size hints to the
  host only on user action; it keeps no history.

## Limits of the installed native build

Until the corresponding native milestones land:

- **No desktop auto-launch/focus.** The extension and native messaging
  protocol have no launch command; the host only persists rows. The popup's
  connected status does not mean the desktop window is running.
- **No persisted capture sizes.** The extension sends `fileSize`/`sizeKind`
  (showFileInfo, manual download, bulk `size`/`fileSize`/`sizeKind`) and the
  worker records sizes on `recentCaptures` where available, but the installed
  native build does not yet persist capture sizes in its queue/rows. Do not
  treat a shown size hint as the size of a queued job or downloaded file.
- File Info rows persist as `awaiting` placeholders; the dialog appears only
  after a GUI resolves them. Stream manifests remain unsupported on the
  direct enqueue path and are rejected there.
- The HLS playlist bridge is experimental and off by default; it is not a
  general streaming downloader, and nothing in the UI claims otherwise.
  Playlists at/over 128 KiB are rejected whole (never relayed partial), so
  the framed native message stays under the host's 256 KiB input limit.

## Verification

- `tests/test_extension_popup_ui.py` runs the popup script in a VM with a
  fake DOM/chrome shim and checks the host status wording, absence of an
  Open-app/HTTP link, privacy-safe recent capture and skip rendering, and the
  size-kind labels. It also checks the extension sources for the size fields.
- `tests/worker_edge_fixes.test.js` runs the packaged-transformed worker
  (exact `release.ps1` rewrite strings, `com.mydm.host`, manifest
  short_name `MyDM`) in a VM and checks observed-evidence takeover,
  cold-start sync, durable-ack semantics, per-item bulk, menu sequencing,
  the HLS frame bound and that the packaged path never calls HTTP.
- `tests/native_extension_bridge.js` (run through its Python wrapper) covers
  the packaged worker against a test host; it is owned separately.
- No native rebuild, native installer run, Program Files modification or
  installation of the packaged extension is needed for these checks.
  Extension-only staging (copy of the installed packaged extension plus
  changed scripts, native-only constants validated) is described above; the
  live Edge run of that staged copy is still pending.

## Capture responsiveness, dedupe and config-driven classification

- **Shared classifier (`extension/classify.js`).** One module owns the media,
  manifest, segment, MIME and noise lists and the stream-hint URL patterns
  used by the worker, the content script and the bulk picker (`bulk.html`
  loads it; `executeScript` passes its snapshot as `args`). The desktop app
  can override the lists through the `/sync` policy fields `media_exts`,
  `segment_exts`, `manifest_exts`, `manifest_types`, `media_types`,
  `url_patterns` and `noise_paths`; missing or empty arrays keep the built-in
  defaults. The worker mirrors the effective snapshot to
  `storage.local.classifyConfig`, which the content script applies on startup
  and on change. The MAIN-world HLS hook keeps a small local manifest test
  (it cannot read the policy snapshot); `tests/classify.test.js` fails if its
  lists drift from the defaults.
- **One File Info prompt per file.** `showFileInfo` sends a deterministic
  `captureId` derived from the tab and the durable URL; overlapping duplicate
  clicks share one in-flight native request on the shared persistent port
  (no per-click host process). The native host dedupes by both
  `(captureId, url)` and, for `awaiting` File Info placeholders, by URL, so a
  double click, a retried message, or an older extension without a
  deterministic id reuses the pending placeholder instead of creating a
  second row and dialog. The worker uses the same pattern for manual
  downloads.
- **Observed metadata is kept.** `mediaDetected` now carries the observed
  size (Content-Length / Content-Range total) and the Content-Disposition
  filename to the content script, which applies them instead of re-probing
  anonymously. `showFileInfo`, manual captures and bulk items use one
  filename precedence: explicit/candidate name, then observed
  Content-Disposition (RFC 5987 `filename*` first), then a media-looking URL
  basename, then page title plus guessed extension. `probeSizes` forwards the
  watcher's observed per-URL request headers and cookies; the host replays
  them through the same-origin/credential-aware probe path, with safe-header
  filtering, and probes up to 100 URLs with a six-worker pool.
- **Soft-error documents are not media.** A media/manifest URL answered with
  `text/html`, XHTML, JSON, plain-text or XML is rejected as a media
  candidate in the worker, content script and probes: its tiny
  Content-Length is never shown as a file size and automatic takeover leaves
  the browser download alone instead of persisting a 37-byte copy. A URL that
  only matched a stream-hint pattern is likewise ignored when the response is
  a document type.
- **Floating button isolation.** The button, tooltip, dropdown and toast live
  in one shadow root attached to a zero-size fixed host element; page CSS
  cannot reach the bar's parts. Geometry is measured (`getBoundingClientRect`
  width, viewport clamping), the media element is watched with a
  `ResizeObserver`, and window resize/zoom clears a dragged pin. SPA
  navigation clears the buttons, pending File Info single-flight keys and
  captures.
- **Capture-to-GUI latency (native GUI path).** `WM_UPDATED` opens a pending
  File Info prompt before the full list refresh / queue pass (after
  refresh-wait claiming); the GUI timer backstop is 1 second instead of 10;
  the worker looks up observed evidence concurrently with the cold-worker
  sync wait; File Info uses the shared persistent native port.
