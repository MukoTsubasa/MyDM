# XDM source review: improvements to MyDM browser capture

> **Status update (18 December 2026):** Retained as historical review
> evidence. For current packaged Edge/Chromium extension and native-host
> claims (native-only `com.mydm.host`, popup status wording, observed-GET
> evidence rules, size kinds, durable-ack manual/bulk rules, cold-start
> sync and extension-only staging),
> [`native/BROWSER_EXTENSION.md`](native/BROWSER_EXTENSION.md) is
> authoritative; earlier capture/HTTP-fallback statements below are
> superseded where they conflict. Nothing here clears the parity gate or
> claims a native rebuild.

**Review only; no capture code changed.** Examined
[`subhra74/xdm`](https://github.com/subhra74/xdm) at
[`6803fec37c1530ccad0d69be31eccbffad98da3b`](https://github.com/subhra74/xdm/commit/6803fec37c1530ccad0d69be31eccbffad98da3b)
(master, 2026-11-20). Links below are pinned to that commit so the findings
remain reproducible. XDM's root license is GPL-3.0; review licensing before
copying/adapting source. These are behavioral ideas to implement independently,
not a suggestion to paste XDM code into MyDM.

## How XDM captures, and how MyDM differs

| Concern | XDM source and behavior | MyDM today | Recommended change |
| --- | --- | --- | --- |
| Automatic browser download handoff | [`request-watcher.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/request-watcher.js) pairs `onSendHeaders` and `onHeadersReceived` by request ID, follows redirect origin/final URLs, caches a bounded 60-second set of candidate responses, and excludes failed/non-GET responses. [`app.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/app.js) decides takeover in `downloads.onDeterminingFilename` only with a matching observed GET and enabled policy/host access. | `extension/background.js` captures in `downloads.onCreated`, without correlating the actual browser request, response status, final redirect, or request method. | Cache bounded request evidence and make automatic interception conditional on **matching, replayable GET + successful response**. Otherwise leave browser download untouched. Match `finalUrl` then original URL; preserve redirect source separately. Explicit context-menu sends may use a less certain path but should be marked manual, never silently treated as observed. |
| Replay credentials/metadata | XDM forwards the **headers and Cookie that the browser actually sent**, plus response headers, settled filename, MIME, size, tab/page context and redirect source. [`CaptureHandler.kt`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/xdm-capture/src/main/java/xdm/capture/CaptureHandler.kt) filters hop-by-hop/unsafe headers, sanitizes filename, and keeps source URL distinct from final URL. | `background.js` fetches all cookies for the URL anew, takes `item.referrer` when available, and does not forward observed headers, status or redirects. `native_host/host.py` forwards fewer fields for `enqueue` than HTTP `/enqueue` accepts (`source_url`, `media`, queue/category/description omitted). | Define one validated capture DTO for native and HTTP transports. Carry actual safe request headers and response hints, tab URL/title, observed filename, MIME/size, `source_url` (the redirect *origin*, not just Referer), and a unique capture ID. Keep credentials private end-to-end; use a strict header allowlist/filter and never return them to the extension's public status/config APIs. Use browser cookie lookup only for explicit unobserved links, scoped to the browser cookie store; do not pretend those cookies reproduce the observed request. |
| Handoff reliability | XDM calls `suggest()` and cancels/erases after its observed-request decision, then posts to XDM; the implementation **does not wait for the app's durable acknowledgment** before cancellation ([`app.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/app.js)). | MyDM waits for `/enqueue` success before cancelling an `onCreated` download (safer against an offline app), but the browser can finish concurrently, and a native timeout followed by HTTP fallback can enqueue the same item twice. | Retain MyDM's **acknowledge-before-cancel** advantage. Make ACK mean persisted task, use an idempotency/capture ID across native→HTTP fallback, re-check Chrome download state before cancel/erase, and leave the browser in control on timeout, 4xx, POST, unobserved request, disabled policy, or app crash. Test the race and duplicate behavior explicitly. |
| MV3 lifecycle and policy | [`app.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/app.js) registers listeners synchronously, gates decisions on startup config/host permission and app availability, disables network watchers when disconnected. [`connector.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/connector.js) throttles reconnect, uses a watchdog, and applies versioned app-state updates. | MyDM registers listeners but relies on async settings reads per event and a native connection/fallback; `onInstalled` writes default capture settings even on extension update. It does not share a reliable desktop policy snapshot with the automatic capture decision. | Preserve user toggles across extension updates; on worker restart wait for the saved settings and an app policy/availability check before intercepting. Keep connection attempts bounded; if app not ready, **fail open** to browser. Share a minimal versioned capture-policy snapshot (allowed extensions, blocked hosts, enabled flag) without private config or signed URLs. |
| Media detection | XDM's [`request-watcher.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/request-watcher.js), [`MediaFilter.kt`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/xdm-capture/src/main/java/xdm/capture/MediaFilter.kt), and [`VideoHelper.kt`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/xdm-capture/src/main/java/xdm/capture/VideoHelper.kt) use successful response status, path/MIME, resource type, size, deduplication and separate handling of HLS/DASH/whole-file media/track fragments/subtitles. | `background.js` forwards any matching MIME response to the tab without checking status, method, size, blocked-site policy, or whether it is merely a segment; `content.js` can offer `.ts` segments. Candidates are kept by URL with no obvious cap/TTL. | Classify by response evidence rather than URL suffix alone. Reject 403/410/non-GET, exclude segments from *standalone* download choices, cap candidate counts and age, group renditions under a source, and keep button/popup aligned with actually downloadable items. Respect the existing category and media pipeline; do not claim unsupported track-merging or subtitles work. |
| Signed/one-use playlists | XDM's [`hls-hook.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/hls-hook.js) uses a MAIN-world fetch/XHR response hook, reads **only small verified HLS playlist text** from cloned/finished responses; [`hls-relay.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/hls-relay.js) relays it; the watcher pairs body with a real observed response from that tab/URL before sending to the app. | `content.js` patches `window.fetch`/`XMLHttpRequest.open` from a normal isolated-world content script; this does not reliably intercept the page's own requests and sees URLs *before* success or body. Re-fetching a signed manifest may return 403. | If this use case is needed, add a separately registered MAIN-world, opt-in/bounded HLS hook. Relay only capped `#EXTM3U` text over the isolated world; correlate with a real 2xx observed response, tab and exact URL; validate and parse safely in the app. Do **not** expose playlist content or signed URLs over general status IPC. Fall back to a normal fetch if no verified body is available. Avoid invasive hook behavior on blocked sites. |
| Bulk capture | XDM's [`collector.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/collector.js), [`classify.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/classify.js), and [`bulk.js`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/browser-extension/chrome-extension/bulk.js) collect links, images and Resource Timing **on user action**, time-slice DOM scanning, classify evidence, hide API/stream noise, and offer a selectable picker. An optional explicit reload captures more resources. | MyDM `downloadAll` iterates supplied items and sends sequential `/enqueue` requests, with no browser-side classification/selection in this path. | Add an opt-in bulk picker (selected links vs full page; categories, size/extension filters, dedupe, source page). Bound scans, probe concurrency and batch size; no automatic full-page crawl. Submit only user-selected items with a bounded batch request and per-item outcomes. Explicit reload must warn about form state and never happen automatically. |
| Privacy and local server | XDM's [`BrowserIntegration.kt`](https://github.com/subhra74/xdm/blob/6803fec37c1530ccad0d69be31eccbffad98da3b/xdm-app/src/main/java/xdm/integration/BrowserIntegration.kt) rejects unexpected `Host` and non-extension `Origin` before body parsing and limits request bodies. Its model is worth evaluating, not assuming perfect. | `app/ipc.py` sends `Access-Control-Allow-Origin: *` for all routes, accepts OPTIONS universally, and exposes unauthenticated state-changing `/enqueue`, `/file-info`, `/control`, `/queues`, `/probe` and `/stream-sizes`; `_json_body` reads an arbitrary advertised length. A page may reach the loopback listener. Status returns filenames/IDs/settings, although it avoids URLs and credentials. | **First priority before expanding capture:** require loopback bind and exact Host validation, restrict Origin to the installed extension (and deliberate local UI/native clients), restrict CORS, cap bodies and fields per route, require an authenticated native/extension channel or per-install secret for mutations, block rebinding and untrusted page requests, and keep browser-visible GET responses minimal. Guard probe/stream-size URLs against SSRF/private-network targets and redirects; never log full signed URLs, Cookie, Authorization, or raw request bodies. Test browser-page attacks, not only happy paths. |

### Other concrete MyDM defects worth fixing during the work

- `extension/background.js` defaults capture toggles in `onInstalled` without
  checking `details.reason`; an extension update can reset user choices.
- `native_host/host.py` reconstructs `enqueue` from five fields only, so native
  and HTTP fallback have different semantics. Unify mapping and tests; do not
  use unvalidated `action` to select arbitrary IPC routes.
- `extension/content.js` assumes a candidate's extension or MIME is enough;
  its `fetch`/XHR hooks run in the isolated world, and a 2-second DOM scan
  continues even if detection is disabled. Move actual network evidence to the
  worker, use a capped page-world hook only for the HLS-body case, and
  activate/stop scans according to persisted preference and tab lifetime.
- `app/ipc.py` returns success from `/file-info` when it has merely queued a UI
  callback, not when the user has accepted a download. Distinguish
  `accepted_for_display` from `download_persisted` so browser-download
  takeover never treats a dialog request as durable handoff.
- XDM itself logs URL strings in some code paths and cancels before an app
  acknowledgment; **do not copy either practice**. Signed query strings and
  header values are sensitive.

## Implementation order and acceptance criteria

1. **IPC safety first:** add negative tests in `tests/test_idm_features.py`
   and `tests/test_native_host.py` for hostile Origin/Host, rebinding host,
   unauthenticated mutation, excessive JSON, bad field types, SSRF through
   probes and redirects, and no secrets in responses/logs. Preserve a secure
   transport for the installed extension and native host; keep it usable when
   the desktop app is offline (browser continues its download).
2. **One capture contract:** introduce a validated request DTO containing
   capture ID, method, observed/final/source URL, resource/tab context,
   filename/MIME/size/status and explicitly permitted headers. Persist
   idempotency ID before returning success; preserve resume metadata in
   `core/state.py` and `core/downloader.py`. Never expose secret fields in
   `/status` or public browser IPC. Test native/HTTP parity and duplicate
   retries using local fake servers.
3. **Safe takeover:** correlate `onSendHeaders`→`onHeadersReceived` with
   `downloads.onDeterminingFilename` using bounded TTL and host/policy checks.
   Test redirects, signed URLs, POST, missing permission, blocked types/sites,
   403/410, browser already finished, app down, native timeout followed by
   fallback, and extension worker restart. Browser remains owner unless the
   app confirms a persisted task; avoid double downloads and dropped files.
4. **Better media detection:** separate ordinary browser-download takeover
   from passive media candidate discovery. Filter false positives/segments;
   dedupe by tab/source, track navigation and title, bound caching, and
   distinguish *observed* from speculative candidates in UI. Test manifest
   URLs with no extension, false media MIME, one-use HLS and offline fallback.
   Add the HLS body bridge only with strict size/signature/response validation.
5. **Optional bulk picker:** collect on demand, classify and preview choices,
   and send bounded batches with per-item results. Test inaccessible/CORS
   resources, 10k-link pages, repeated URLs, user cancellation and no
   unintended page reload.
6. **Cross-browser/real-world verification:** Chromium MV3 lifecycle, Edge,
   supported Firefox packaging (if offered), file-name prompts, redirects,
   incognito/cookie-store separation, 100/125/150% desktop scaling, and local
   HTTP fixtures. Run `python -m unittest discover -s tests -q` and extension
   lint/tests. Do not send real credentials or signed links to external test
   services. Maintain category output under `C:\Users\Muko\Downloads` and
   chunks under `E:\MyDM temp\`; do not change deletion semantics.

**Out of scope unless independently implemented/tested:** DRM bypass,
universal site-specific extraction, automatic split-track merging, subtitle
support, or periodic synchronization. Do not advertise these as working.
