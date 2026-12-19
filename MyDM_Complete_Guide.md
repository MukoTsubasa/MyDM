# MyDM — Complete Project Guide & Source Archive

> **Status update (18 December 2026):** Retained as a historical snapshot,
> including embedded source. For current packaged Edge/Chromium extension
> and native-host claims (native-only `com.mydm.host`, packaged extension
> ID, popup status wording, size kinds, durable-ack manual/bulk rules,
> cold-start sync and extension-only staging),
> [`native/BROWSER_EXTENSION.md`](native/BROWSER_EXTENSION.md) is
> authoritative; earlier extension/desktop-window/HTTP-fallback statements
> below are superseded where they conflict. Nothing here clears the parity
> gate or claims a native rebuild.

> **Maintenance note (20 November 2026):** This document's embedded source is
> a historical snapshot, not the live code. The current source is in `app/`
> and `core/`. Subsequent work added XDM-inspired controls and a completion
> notification. The latest repair preserves completed status/output paths on
> restart, migrates segment identities for reliable chunk recovery, corrects
> progress bar offsets and fixed connection rows, prevents stale completion
> popups on startup, and keeps UI refreshes running after rendering errors.
> A further UI pass fixed the normal file action (which had accidentally used
> Windows' "Open with" verb), tied completion actions to the completed file's
> path, added visible launch errors, and refreshed the dark, DPI-aware layout
> with responsive list columns.
> The following pass restored the full reference toolbar, darkened the native
> title and custom menu strip, kept Description empty by default, and added a
> double-click File Properties dialog containing the source-page link.
> A later pass matched IDM's list font and window size, routed new downloads to
> existing category folders, moved chunk storage to `E:\MyDM temp`, added
> Pillow-rendered anti-aliased toolbar icons and snapped Windows icon sizes.
> The latest pass rebuilt the menu bar around IDM's commands, added tabbed
> Options (capture policy, per-host threads, proxy, site logins, sounds),
> batch/import/export/drop-target/grabber actions, real scheduling and queue
> controls, sorting/search/column customization, and removed legacy JSON
> metadata sidecars.
> Run `python -m unittest discover -s tests -q` for current regression tests.

Generated: 19 November 2026
Project root: `C:\Users\Muko\Documents\Default Project\MyDM`

This single document contains:
1. A chronological recap of the whole conversation.
2. What was analysed (Internet Download Manager) and why Python was chosen.
3. The feature set, architecture, and file map.
4. The exact current state of this machine (paths, extension ID, native host, IPC).
5. Run / maintenance instructions and known limitations.
6. The **complete source code** of every text file in the project.

---

## 1. Conversation recap (chronological)

1. **Initial request:** Analyse `C:\Program Files (x86)\Internet Download Manager` and build a similar
   application in the same language if possible, with multithreaded downloads, browser extensions that
   capture downloads, and IDM-style streaming-video detection (floating "Download this video" button).

2. **IDM analysis:** The install was inspected. `IDMan.exe` imports `mfcm90.dll` → IDM is **C++/MFC 9.0**
   (Visual Studio 2008), with kernel drivers (`idmwfp*.sys`, `idmtdi*.sys`) and browser extensions
   (`IDMGCExt.crx`, `IDMEdgeExt.crx`, `idmmzcc*.xpi`). Its `content.js` uses `MutationObserver`/
   `IntersectionObserver`, injects `document.js`, and talks to the desktop app via native messaging.

3. **First build (Python):** No C++ compiler and no .NET SDK were available, so Python 3.14 was chosen.
   Built: threaded segmented engine, tkinter GUI, HTTP IPC, Chromium MV3 extension, native host, tests.

4. **Blueprint upgrade (`idm_architecture_python_alternative_blueprint.md`):** Added filename-resolution
   pipeline (RFC 5987/8187), SQLite WAL persistence, dynamic midpoint splitting, token-bucket rate
   limiting, categories/queues/scheduler, edge-case handling (200-vs-206, 416, ETags, disk space), CLI.

5. **GUI matching + expired-link refresh (`..._expanded.md`):** Rebuilt the GUI to match IDM's screenshot
   (dark theme, categories sidebar, toolbar, columns). Added re-resolution of expired signed links by
   reloading the capture page, discovering `video_url`/`get_file` links, fingerprint-matching the
   correct quality, and resuming from existing segments.

6. **Edge installation:** HKCU policy was locked (non-admin), so the extension was installed through Edge's
   own UI via UI Automation: Developer mode → Load unpacked. Kept the browser open throughout.

7. **IDM-style capture flow:** Added the in-page **▶ Download this video ⓘ ✕** button and the native
   **Download File Info** dialog (URL, Category, Save As, Description, size,
   Download Later / Start Download / Cancel).

8. **Real-world debugging:** The reference page used a Kaltura-style `#kt_player` with no `<video>` until
   Play, `video_url` in inline scripts, and `.mp4/?token=` URLs. Fixed the regex, added script scanning,
   `webRequest` Content-Type sniffing, and player-container anchoring.

9. **Progress UI iteration:** Added live progress popup with per-connection table, anti-flicker value
   holding, blue progress bar, topmost window, multiple simultaneous popups, auto-close on completion,
   cancel-as-pause, drag-and-drop button, truncated names, viewport-clamped dropdown, tooltip timing,
   stream-only capture, duplicate-name prompts, and a fix for pause/resume spawning extra workers.

10. **Rename:** Project renamed from `PyDownloadManager` to **MyDM**; config moved to `%APPDATA%\MyDM`;
    native host renamed to `com.mydm.host`; Edge extension reloaded from the new path.

11. **This document:** Requested a single Markdown containing the chat, relevant info, and all source.

---

## 2. What MyDM is

An IDM-style download manager built in **Python 3.14** (standard library only) with Chromium and Firefox
browser extensions.

### Features
- Dynamic multithreaded segmented downloads with midpoint work-stealing and retry/backoff.
- SQLite WAL persistence: jobs, segments, crash recovery, resume from byte offsets.
- Full filename resolution pipeline: `filename*` (RFC 5987/8187) → `filename` → redirected URL →
  original URL → fallback + Content-Type/magic-byte inference; sanitisation, reserved names, dedupe.
- HLS/DASH manifest parsing, parallel segment download, AES-128 hook, ffmpeg remux.
- Token-bucket rate limiting (global + per job), categories, queues, scheduler.
- ETag/Last-Modified validation, 200-vs-206 fallback, 416 handling, signed-URL refresh, checksums.
- Browser capture with cookies/referer, media detection, floating button with stream dropdown,
  native "Download File Info" dialog and live per-connection progress popup.
- Expired-link refresh: revisit capture page, fingerprint-match the same quality, resume existing bytes.
- CLI/daemon (`cli.py`) and HTTP IPC (`127.0.0.1:20260`).

### Why Python
IDM is C++/MFC 9.0; this machine has no C++ compiler and no .NET SDK. Python is the closest practical
choice with tkinter already installed. Extensions are JavaScript/MV3 — as in IDM.

---

## 3. Architecture / file map

```
MyDM/
├─ run.py                     GUI launcher
├─ cli.py                     headless CLI / daemon
├─ core/
│  ├─ downloader.py           engine, dynamic segments, scheduler, pause/resume, refresh
│  ├─ state.py                SQLite WAL job/segment state
│  ├─ ratelimit.py            token-bucket limiter
│  ├─ categories.py           routing rules
│  ├─ media.py                HLS/DASH parser + downloader + remux
│  ├─ linkrefresh.py          expired-link re-resolution
│  └─ utils.py                filename resolver, sanitising, helpers
├─ app/
│  ├─ main.py                 tkinter GUI, File Info + progress dialogs
│  └─ ipc.py                  localhost HTTP bridge (/enqueue, /file-info, /probe, ...)
├─ native_host/               stdio native messaging host + install/uninstall
├─ extension/                 Chromium MV3 extension
├─ firefox_extension/         Firefox WebExtension
├─ tests/                     21 tests incl. range server, HLS E2E, refresh E2E
├─ tools/                     live_check.py, refresh_check.py
└─ build/                     CRX + PEM used during installation experiments
```

### Current machine state
- Project: `C:\Users\Muko\Documents\Default Project\MyDM`
- Config/DB: `%APPDATA%\MyDM` (`config.json`, `downloads.sqlite3`)
- Native host: `com.mydm.host` registered in HKCU for Chrome and Edge.
- Edge extension: **MyDM Integration 1.0.0**, unpacked, ID `egoomnbdnhecnhpcpgkegbbpplchjlha`, enabled.
- IPC: `http://127.0.0.1:20260`
- After editing extension files, click **Reload** on `edge://extensions`.

---

## 4. Run / maintain

```powershell
cd "C:\Users\Muko\Documents\Default Project\MyDM"
python run.py
python cli.py daemon
python cli.py add "URL" --threads 12 --source "https://capture-page/"
python cli.py list
python cli.py refresh-link <id>
python tools\live_check.py
python tools\refresh_check.py
python -m unittest discover -s tests -v
```

### Known limitations
- HLS/DASH manifests are downloaded raw; ffmpeg remux requires ffmpeg on PATH.
- MSE/blob-only streams cannot always be reduced to one file from the DOM.
- No kernel-level traffic sniffing (extension capture only).
- No site grabber, proxy/auth UI, themes/i18n, tray icon, or quotas.

---

## 5. Full source code

The following sections contain every text source file in the project (binary assets such as icons,
SQLite databases and compiled caches are omitted).


### `README.md`

```markdown
# MyDM

An IDM-style download manager built in **Python 3.14** (standard library only)
with Chromium and Firefox browser extensions. It follows the architecture in
`idm_architecture_python_alternative_blueprint.md`.

## What it does

- **Dynamic multithreaded downloads** — ranged-GET probe, byte-range workers,
  and **midpoint work-stealing** when one segment lags (blueprint §1.1).
- **Persistent state / crash recovery** — SQLite (WAL) job + segment tables;
  interrupted jobs are restored as paused and resume from their offsets (§1.2, §4.3).
- **Full filename resolution pipeline** — `filename*` (RFC 5987/8187) →
  `filename` → redirected URL → original URL → fallback + Content-Type
  extension, with traversal stripping, Windows reserved-name guards and
  multi-part extension dedup (§3).
- **HLS / DASH support** — master playlist variant selection, `.m3u8`/`.mpd`
  segment parsing, parallel segment fetch, ordered concatenation, optional
  AES-128 decryption and ffmpeg remux to MP4 (§4.4 Phase 4).
- **Queues & scheduler** — named queues with concurrency limits, scheduled
  start/end windows, global and per-download **token-bucket** speed limits (§2.1, §4.4 Phase 3).
- **Categories** — ordered rules route finished files into Video/Music/
  Archives/Programs/Documents/Images folders.
- **Validators & edge cases** — ETag/Last-Modified change detection, `200 OK`
  on a Range request fallback, `416` handling, disk-space pre-check, signed URL
  refresh without losing segments, checksum verification (§4.5).
- **Browser integration** — MV3 Chromium extension and Firefox WebExtension
  capture downloads, forward cookies/referer, and show a floating
  **"Download this video"** panel when media is detected. Native messaging host
  with local HTTP IPC fallback.

## Layout

```
MyDM/
├─ run.py                       # GUI launcher
├─ cli.py                       # headless CLI / daemon
├─ core/
│  ├─ downloader.py             # engine, dynamic segments, scheduler
│  ├─ state.py                  # SQLite WAL job/segment state
│  ├─ ratelimit.py              # token-bucket limiter
│  ├─ categories.py             # routing rules
│  ├─ media.py                  # HLS/DASH parser + downloader + remux
│  └─ utils.py                  # filename resolver, sanitising, helpers
├─ app/                         # tkinter GUI + HTTP IPC
├─ native_host/                 # Chrome/Edge/Firefox native messaging host
├─ extension/                   # Chromium MV3 extension
├─ firefox_extension/           # Firefox WebExtension
└─ tests/                       # 16 tests incl. HLS end-to-end
```

## Run

```bat
python run.py                       # GUI
python cli.py daemon                # headless daemon
python cli.py add URL --threads 12 --queue Nightly
python cli.py list
python cli.py speed <id> 1048576
python cli.py refresh <id> <new-signed-url>
python cli.py global-speed 2097152
```

IPC listens on `http://127.0.0.1:20260` (configurable). Enqueue directly:

```python
import json, urllib.request
req = urllib.request.Request("http://127.0.0.1:20260/enqueue",
    data=json.dumps({"url": "https://example.com/file.zip", "threads": 8,
                     "speed_limit": 1048576, "queue": "Nightly"}).encode(),
    headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(req).read().decode())
```

New IPC endpoints: `/status` (includes queues + global speed), `/global-speed`,
`/queues`, `/categories`, `/control` (pause, resume, cancel, remove, speed,
refresh_url).

## Browser extensions

**Chromium:** `chrome://extensions` → Developer mode → Load unpacked →
select `extension\`.

**Firefox:** `about:debugging` → Load Temporary Add-on → select
`firefox_extension\manifest.json`.

**Current install on this machine:** the Chromium extension is loaded in Edge
as an unpacked extension from `extension\` with ID
`nihibmlkjbinhokgdnchoennmdihbije` (the same install class IDM uses — a local
unpacked extension registered in the Edge profile, not from the store). Keep
`extension\` free of `__pycache__` (Edge rejects directories beginning with
`_`), and reload the extension on `edge://extensions` after editing its files.
The native host `com.mydm.host` is registered in HKCU for Chrome and Edge with
that extension's origin.

Native messaging (optional, IDM-style):

```bat
python native_host\install.py <CHROME_EXTENSION_ID> [FIREFOX_MOZ_EXTENSION_ORIGIN]
```

Registering adds Chrome, Edge and Firefox registry keys. The extension prefers
native messaging and falls back to HTTP IPC. Remove with
`native_host\uninstall.py`.

## GUI

`python run.py` opens an IDM-style dark window:

- **Toolbar:** Add URL, Resume, Stop, Stop All, Delete, Delete C..., Options,
  Scheduler, Start Qu..., Stop Qu..., Grabber, Tell a Friend.
- **Left sidebar:** All Downloads / Compressed / Documents / Music / Programs /
  Video, plus Unfinished, Finished, Grabber projects and Queues (click to filter).
- **Task list columns:** File Name, Size, Status, Time left, Transfer rate,
  Last Try Date, Description. Right-click a row for Resume / Stop / Cancel /
  Refresh link / Open file / Open folder / Delete. **View → Details** toggles a
  per-segment progress panel.

## XDM-inspired behaviour

- **403/429 discrimination**: a refusal while other connections are still
  receiving data is treated as a server connection limit and retried with
  backoff, not as an expired link (no needless page re-scrape).
- Strict **Content-Range start validation** on resume; `If-Range` sent on every
  ranged request so a changed file yields a clean restart instead of a
  misaligned slice.
- **Fixed connection slots** in the progress window (bytes accumulate across
  pieces that reuse a slot), one rounded segment bar filled at absolute byte
  offsets, and tail-friendly splitting (256 KB minimum).
- Failed segments are revived before new splits; jittered chunk reads;
  interruptible rate limiter.
- **Completion popup**: always-on-top but never focus-stealing, with Open file /
  Open folder / Verify checksum / Don't show again.
- **Duplicate dialog** distinguishes same-URL from same-name clashes and shows
  name/size/source with Overwrite / Numbered name / Cancel.
- Contextual row actions and the IDM-style right-click menu (Open, Open with,
  Open folder, Move/Rename, Redownload, Resume/Stop, Refresh address, Remove,
  Add to queue, On double click, Properties). Completed items have **no resume**.
- Keyboard shortcuts: `Ctrl+A` select all, `Esc` clear, `Delete` delete,
  `Enter` open.
- Stream sizes are estimated from HLS/DASH playlists (EXACT / AVERAGE / PEAK)
  and shown in the extension's hover bubble and stream dropdown.
- HLS/DASH refuses DRM-protected manifests cleanly; optional external AES
  key/IV via `MYDM_HLS_KEY` / `MYDM_HLS_IV`, and
  `MYDM_SKIP_UNAVAILABLE=1` to continue past dead fragments.

## Storage, chunk files & recovery

Downloads follow IDM's on-disk model:

- Each connection writes to its **own chunk file** under
  `<download folder>/.mydm-parts/<task id>/seg_00000.part`, etc.
- When every chunk finishes they are **merged in byte order** into a
  `<name>.part` file, verified against the expected size, atomically renamed to
  the final filename, and then **moved into the folder for its category**
  (`Video`, `Music`, `Compressed`, …) via the category rules.
- Chunk size is the authoritative progress record, so a crash or forced close
  resumes from the exact bytes already on disk.
- Closing the app **no longer deletes jobs**: active downloads are paused and
  persisted, and all downloads reappear (paused) on the next launch.

## IDM-style video capture flow

The extension now reproduces IDM's exact interaction pattern:

1. `content.js` watches `<video>`/`<audio>` elements, parses media URLs from
   inline JS player configs (`video_url`, `video_alt_url`, `sources`, `file`,
   `src` — including the `.mp4/?token=` form used by Kaltura-style players),
   and receives URLs sniffed by the background worker from response
   `Content-Type: video/*` headers. It then places a small glassy
   **▶ Download this video ⓘ ✕** button at the top-right of the player,
   following scroll/resize. This covers players that only create `<video>` on
   Play (e.g. `#kt_player`) and MSE/blob streams whose URL is never in the DOM.
2. Clicking it sends a `showFileInfo` message to the background worker, which
   forwards it through native messaging (`action: fileInfo`) or the local HTTP
   endpoint `POST /file-info`.
3. The desktop app opens a native **Download File Info** dialog showing URL,
   Category (with `+`), Save As (with browse), a "Remember this path for
   'Video' category" option, Description and the probed file size — with
   **Download Later / Start Download / Cancel** buttons.
4. Choosing Start queues and starts the job immediately; Download Later queues
   it as paused; Cancel discards it. Starting or resuming also opens an IDM-style
   **live progress window** (title shows `NN% filename`, status / file size /
   downloaded / rate / ETA / resume capability, overall bar, Pause / Cancel,
   and a per-connection segment map with a "Downloaded / Info" table).
5. The button's **▾ caret** expands a drop-down listing every captured stream
   with its name, type and probed size, plus **Download all**. Hovering shows a
   bubble with the file type and size for a single stream, or `(N MP4 files)`
   for several. Reloading the page re-runs detection, so the list refreshes.
   The app probes sizes via `POST /probe` (native messaging fallback included).

Dynamic columns in the GUI hold their last known value while a worker stalls,
so they never flash blank and repopulate.

After editing extension files, click **Reload** on the extension's card at
`edge://extensions` (the extension is unpacked).

## Expired-link refresh

Every job remembers the **page it was captured from** (the extension sends the
tab URL; CLI uses `--source`, the GUI has a "Captured from" field). On a
`403`/`410` the engine automatically:

1. reloads that page,
2. discovers candidate URLs in JS player variables (`video_url`,
   `video_alt_url`, `video_alt_url2`), `<video>`/`<source>`/`<a>` tags and raw
   HTML,
3. fingerprints links by the hash inside their signed token and picks the
   variant matching the expired link (same quality),
4. installs the fresh URL and retries **from the existing byte offsets**.

Manual equivalent: right-click → **Refresh link**, or:

```powershell
python cli.py refresh-link <id>
```

Live check (3 MiB only — pauses and cancels, never completes the file):

```powershell
python tools\refresh_check.py
```

## CDN / hotlink-protected links

Some CDNs (for example `vcdn.porndd.com`) answer `403 X-Edge-Auth-Status: denied`
unless the request carries a Referer from the issuing site. The engine now:

- derives `https://porndd.com/` automatically from a CDN subdomain when no
  Referer was supplied (an explicit Referer from the browser extension always
  wins);
- probes with a **3 MiB ranged GET** instead of 1 byte, verifies real data
  flows, and credits those bytes to the first segment so nothing is downloaded
  twice;
- preserves a browser-provided filename hint, so a captured download keeps the
  name the site chose (e.g. `Emma Choice - Detention JOI Fuck Creampie.mp4`)
  instead of the CDN's hash filename;
- reports `NEEDS_REFRESH` / `AUTH_REQUIRED` / `RANGE_IGNORED` error codes for
  actionable failures.

CLI equivalent:

```powershell
python cli.py add "URL" --referer "https://porndd.com/" --filename "name.mp4"
```

Live start+pause check (fetches only 3 MiB, then pauses and cancels — never
downloads the full file; the bundled token expires, pass a fresh URL as needed):

```powershell
python tools\live_check.py
python tools\live_check.py "https://.../remote_control.php?..."
# or: $env:PYDM_TEST_URL = "https://..."; python tools\live_check.py
```

## Tests

```bat
python -m unittest discover -s tests -v
```

25 tests cover segmented download integrity, pause/resume, persistence across app restarts, chunk files & merge,
dynamic splitting, filename resolution, rate limiting, category routing,
HLS/DASH parsing, a full HLS end-to-end download, and the native-host protocol.

## Remaining gaps vs IDM

- Site grabber / recursive spider, multi-language UI, tray icon and themes.
- Proxy / NTLM/Kerberos authentication UI (header/cookie forwarding works).
- Per-queue byte quotas and power actions after queue completion.
- AES-128 HLS needs `pycryptodome` installed; ffmpeg must be on PATH for remux.
- Firefox native messaging needs the real `moz-extension://` origin from
  `about:debugging` passed to `install.py`; otherwise HTTP IPC is used.
- Repeated root directories are stored in SQLite, not yet a separate "downloads
  database" import/export UI.
```

### `cli.py`

```python
"""Headless CLI / daemon for MyDM.

Examples:
    python cli.py daemon
    python cli.py add https://example.com/file.zip --threads 12 --queue Nightly
    python cli.py list
    python cli.py pause <id>
    python cli.py speed <id> 1048576
    python cli.py refresh <id> https://cdn.example.com/new-signed-url
    python cli.py global-speed 2097152
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.ipc import IPCServer
from core import DownloadEngine
from core.utils import APPDATA_DIR, format_size, format_speed


def base_url(args) -> str:
    return f"http://127.0.0.1:{args.port}"


def request(args, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        base_url(args) + path, data=data,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def cmd_daemon(args) -> int:
    config_path = os.path.join(APPDATA_DIR, "config.json")
    config = {}
    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            config = json.load(fh)
    except Exception:
        pass
    engine = DownloadEngine(
        dest_dir=args.dir or config.get("download_dir") or os.path.join(os.path.expanduser("~"), "Downloads", "MyDM"),
        threads=args.threads or config.get("threads") or 8,
        max_concurrent=args.max_concurrent or config.get("max_concurrent") or 3,
        global_speed_limit=args.speed or 0,
        queue_limits={"Nightly": args.max_concurrent or 2},
    )
    ipc = IPCServer(engine, port=args.port)
    if not ipc.start():
        print(f"Port {args.port} is already in use.", file=sys.stderr)
        return 1
    print(f"MyDM daemon listening at {ipc.address}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down…")
        ipc.stop()
        engine.shutdown()
    return 0


def cmd_add(args) -> int:
    result = request(args, "/enqueue", {
        "url": args.url, "filename": args.filename, "threads": args.threads,
        "queue": args.queue, "speed_limit": args.speed, "category": args.category,
        "media": args.media, "referer": args.referer,
        "source_url": args.source or args.referer,
    })
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


def cmd_list(args) -> int:
    status = request(args, "/status")
    tasks = status["tasks"]
    if not tasks:
        print("No downloads.")
        return 0
    print(f"{'ID':<10} {'STATUS':<12} {'PROGRESS':>8} {'SIZE':>12}  NAME")
    for task in tasks:
        pct = int(task["progress"] * 100)
        print(f"{task['id'][:10]:<10} {task['status']:<12} {pct:>7}% "
              f"{format_size(task['size']):>12}  {task['filename']}")
    print(f"\nQueues: {status.get('queues')}")
    print(f"Global limit: {format_speed(status.get('global_speed', 0))}")
    return 0


def _control(args, action: str, extra: dict | None = None) -> int:
    payload = {"id": args.id, "action": action}
    payload.update(extra or {})
    result = request(args, "/control", payload)
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


def cmd_global_speed(args) -> int:
    request(args, "/global-speed", {"rate": args.rate})
    print(json.dumps({"ok": True}))
    return 0


def cmd_queue(args) -> int:
    print(json.dumps(request(args, "/queues", {"name": args.name, "limit": args.limit})))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="mydm", description="MyDM CLI")
    parser.add_argument("--port", type=int, default=20260, help="IPC port")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("daemon", help="run a headless download daemon")
    p.add_argument("--dir", help="download directory")
    p.add_argument("--threads", type=int)
    p.add_argument("--max-concurrent", type=int, dest="max_concurrent")
    p.add_argument("--speed", type=float, help="global speed limit in bytes/s")
    p.set_defaults(func=cmd_daemon)

    p = sub.add_parser("add", help="enqueue a URL")
    p.add_argument("url")
    p.add_argument("--filename")
    p.add_argument("--threads", type=int)
    p.add_argument("--queue", default="Default")
    p.add_argument("--speed", type=float, default=0)
    p.add_argument("--category", default="General")
    p.add_argument("--media", action="store_true", help="force HLS/DASH handling")
    p.add_argument("--referer", help="Referer for hotlink-protected CDNs")
    p.add_argument("--source", help="capture page URL used to refresh expired links")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="list downloads")
    p.set_defaults(func=cmd_list)

    for name, action in (("pause", "pause"), ("resume", "resume"),
                         ("cancel", "cancel"), ("remove", "remove")):
        p = sub.add_parser(name, help=f"{name} a download")
        p.add_argument("id")
        p.set_defaults(func=lambda a, act=action: _control(a, act))

    p = sub.add_parser("speed", help="set per-download speed limit")
    p.add_argument("id")
    p.add_argument("rate", type=float, help="bytes per second (0 = unlimited)")
    p.set_defaults(func=lambda a: _control(a, "speed", {"rate": a.rate}))

    p = sub.add_parser("refresh", help="update a signed/expiring URL")
    p.add_argument("id")
    p.add_argument("url")
    p.set_defaults(func=lambda a: _control(a, "refresh_url", {"url": a.url}))

    p = sub.add_parser("refresh-link", help="re-resolve an expired link from its capture page")
    p.add_argument("id")
    p.set_defaults(func=lambda a: _control(a, "refresh"))

    p = sub.add_parser("global-speed", help="set the global speed limit")
    p.add_argument("rate", type=float)
    p.set_defaults(func=cmd_global_speed)

    p = sub.add_parser("queue", help="create or update a queue")
    p.add_argument("name")
    p.add_argument("limit", type=int)
    p.set_defaults(func=cmd_queue)

    args = parser.parse_args()
    try:
        return int(args.func(args) or 0)
    except (urllib.error.URLError, ConnectionRefusedError):
        print(f"Cannot reach the daemon at {base_url(args)}. Is it running?", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

### `idm_architecture_python_alternative_blueprint.md`

```markdown
# Comprehensive Guide: How Internet Download Manager Works & Building a Python-Powered Alternative

**Internet Download Manager (IDM)** accelerates, resumes, schedules, and organizes file transfers over HTTP, HTTPS, FTP, and media streaming protocols by pairing a multi-connection transfer engine with browser extensions, persistent transfer state, and rule-based file routing.

This document provides an in-depth technical breakdown of how IDM operates, its complete feature set and configuration surface, how filenames are resolved from server responses, and a complete engineering blueprint for building an alternative using a **Python download engine**.

---

## 1. Deep Dive: How Internet Download Manager Works

### 1.1 Connection Multiplexing & Dynamic File Segmentation
Standard web browsers generally fetch a file over a single connection. Many origin servers or CDNs cap bandwidth per connection rather than per client IP or session. IDM overcomes per-connection throttling and improves throughput on high-latency or lossy links through **dynamic segmentation**:

1. **Capability & Metadata Probing:**
   * Before committing to parallel slices, the engine inspects response headers (`Content-Length`, `Accept-Ranges`, `Content-Disposition`, `Content-Type`, `ETag`, `Last-Modified`).
   * Because some servers do not return accurate headers on `HEAD` requests (or block `HEAD`), engines often fall back to a `GET` request with `Range: bytes=0-0` (or `bytes=0-1023`) to verify whether the server responds with `206 Partial Content` and a valid `Content-Range` header (e.g., `Content-Range: bytes 0-0/52428800`).
2. **Worker Pool & Byte-Range Slices:**
   * When byte ranges are supported and `Content-Length` is known, the file `[0, total_size - 1]` is partitioned across active connections.
   * Each worker sends an HTTP request with `Range: bytes=<start>-<end>` and writes received bytes at offset `<start>` in the target/temporary storage.
3. **Dynamic Splitting (Work Stealing / Midpoint Splitting):**
   * Static slicing suffers from the "straggler problem": if 7 of 8 connections finish early and 1 slow connection still holds a large remaining chunk, 7 workers sit idle.
   * Dynamic segmentation monitors remaining byte intervals across active tasks. When a worker finishes or when a large un-downloaded span remains, the coordinator splits the largest remaining span at its midpoint (subject to a minimum split threshold, such as 256 KB–1 MB, so tiny slices do not waste HTTP/TLS overhead) and assigns the second half to a free or newly spawned worker up to the configured max connection limit.
4. **Connection Reuse, Fallback & Validation:**
   * Persistent connections (`Keep-Alive` / HTTP/2 multiplexing) reduce TCP/TLS handshake overhead across retries and new segments.
   * If a server ignores `Range` and returns `200 OK` instead of `206 Partial Content`, the engine must detect the status code mismatch immediately so it does not overwrite or misalign byte offsets.
   * If `Accept-Ranges` is `none` or `Content-Length` is absent (e.g., live or unbuffered `Transfer-Encoding: chunked` streams), the engine degrades gracefully to a single sequential stream.

### 1.2 Resume, Crash Recovery & File Assembly
* **Persistent Segment Map:** Every download job maintains a map of byte intervals (`[start, end]`, `bytes_written`, `state`: pending / active / completed / failed) alongside request metadata (effective URL after redirects, headers/cookies/auth, file size, validators like `ETag`/`Last-Modified`, target path, and category).
* **Resuming After Pause or Disconnect:** When resumed, only uncompleted byte intervals are queued as new `Range` requests. Any partial/in-flight byte range that was interrupted mid-packet is safely re-requested from its last persisted contiguous offset.
* **Validator Awareness:** If a remote file changed while paused (e.g., `ETag` or `Last-Modified` changed, or `Content-Length` differs), a robust download manager warns the user or restarts cleanly rather than stitching mismatched bytes from two versions of a file.
* **Temp Storage & Finalization:** Engines either pre-allocate a single `.part`/`.dm` file (or sparse file) and write at exact byte offsets, or write per-segment temporary files and concatenate/verify them into the final destination file upon completion, followed by optional hash verification (MD5, SHA-1, SHA-256) and antivirus scanning.

### 1.3 Browser Integration & Media Stream Detection
* **Download Interception:** A browser extension (WebExtensions API for Chromium/Edge/Brave/Opera and Firefox) listens to download creation/requests, captures context that raw URLs lack (such as session `Cookie` headers, `Referer`, `User-Agent`, and POST/auth context where permitted), and forwards the job to the desktop app via a **Native Messaging host**.
* **Bypass Mechanisms:** Users typically have quick toggles (modifier keys like `Alt` or context-menu actions or extension popups) to let the browser handle a file natively when desired.
* **Media & Stream Sniffing:** Extensions inspect media elements, network responses, and streaming manifests:
  * **Progressive Media:** Direct `.mp4`, `.webm`, `.mkv`, `.mp3`, `.flac`, etc.
  * **Segmented / Adaptive Streams:** HLS (`.m3u8` master/media playlists with `.ts`/`.m4s` segments and optional AES-128 encryption keys) and MPEG-DASH (`.mpd` manifests with initialization and media segments).

---

## 2. Full Feature Set & Configuration Reference

### 2.1 Core Capabilities
* **Multi-Connection Acceleration:** Configurable concurrent connections per file (commonly 1 to 32) with dynamic chunk splitting.
* **Full Pause & Resume:** Survives network drops, sleep/hibernation, application restarts, and system reboots.
* **Multi-Browser Support:** Integration with Chromium-based browsers and Firefox via extension + native messaging bridge, plus "Download all links" / selection capture.
* **Multiple Queues & Scheduling:** Independent queues (e.g., Main Queue, Nightly Heavy Queue, Sync Queue) with start/stop times, periodic synchronization intervals, per-queue concurrency limits, and end-of-queue power actions (sleep, hibernate, shut down, disconnect).
* **Bandwidth Throttling & Quotas:** Global speed cap, per-download or per-queue caps, and time-window/quota throttling (e.g., full speed during off-peak hours, capped speed or byte quota during peak hours).
* **Categories & Automatic Organization:** Auto-routing completed files into directories by extension (Compressed/Archives, Documents, Music, Programs, Video, etc.), custom categories, or domain/URL rules.
* **Site Grabber / Spider:** Recursive crawling and downloading of matching files or media from a starting URL with depth limits, include/exclude wildcards or regex filters, size filters, and scheduled re-sync.
* **Authentication & Proxy Management:** HTTP/HTTPS/FTP credentials, proxy servers (HTTP/HTTPS/SOCKS), and authentication methods (Basic, Digest, NTLM, Kerberos/Negotiate).
* **Batch & Clipboard Tools:** Import URL lists from text files or clipboard, bulk rename/path editing, and export/import transfer lists.
* **UI, Themes & Localization:** Light and Dark mode support, customizable columns/toolbars, progress graphs, and multi-language interfaces.

### 2.2 Detailed Configuration Categories & Settings

| Settings Area | Key Configurable Parameters & Options | Purpose & Behavior |
| :--- | :--- | :--- |
| **General** | Browser integration toggles per browser; monitored file extensions list; bypass hotkey/key; default save directory; download panel appearance/position; startup behavior | Controls how downloads are intercepted, where files land by default, and how UI prompts appear |
| **Connection** | Connection speed preset; max connections per download (e.g., 1–32); max retry attempts; retry delay/backoff; connection & read timeouts; global / per-download speed limit | Tunes concurrency, resilience against transient network failures, and bandwidth usage |
| **Downloads / File Types** | File extensions assigned to IDM vs. browser; automatic category rules; custom category names & folders; temporary directory location; post-download actions (AV scan, open file, run script) | Separates media/archives/installers from HTML/small assets and organizes output directories |
| **Queues & Scheduler** | Queue definitions; max concurrent downloads per queue; scheduled start/end timestamps; repeat/sync interval; post-queue action (None, Sleep, Hibernate, Shutdown, Disconnect) | Automates large/off-peak transfers and unattended system power-down |
| **Proxy & Dial-Up** | Proxy enable/disable; protocol/host/port; proxy username/password; bypass list (localhost/intranet); dial-up/network connection & hang-up rules | Routes traffic through corporate/privacy proxies and manages network connections |
| **Site Grabber** | Max crawl depth; same-host / subdomain / external link rules; file extension & size filters; concurrent spider connections; HTML/CSS/media parsing rules | Controls scope, politeness, and file selection during recursive site downloads |
| **Advanced** | User-Agent string; redirect handling; cookie/header forwarding rules; hash/integrity checks; logging/debug verbosity; custom protocols/ports | Fine-tunes edge-case HTTP behavior, compatibility, and diagnostics |

---

## 3. How Servers Send Filenames & How Naming Resolution Works

Dynamic endpoints (such as `/download?file_id=8841` or `/export/csv`) often obscure the real filename in the request URL. A reliable download manager resolves the final filename through a strict **precedence pipeline**, followed by **sanitization** and **collision resolution**.

### 3.1 Where Filenames Come From (In Priority Order)

1. **`Content-Disposition` Header — Extended Parameter (`filename*`):**
   * Defined by RFC 5987 / RFC 8187: `Content-Disposition: attachment; filename="fallback.zip"; filename*=UTF-8''%E6%97%A5%E6%9C%AC%E8%AA%9E%20archive.zip`
   * Format is `<charset>'<language>'<percent-encoded-octets>`. Decoding with the specified charset (typically `UTF-8`) preserves international characters and spaces accurately.
2. **`Content-Disposition` Header — Standard Parameter (`filename`):**
   * Example: `Content-Disposition: attachment; filename="Annual_Report_2026.pdf"` or `inline; filename=data.csv`.
   * May be double-quoted (supporting backslash escapes like `\"` and `\\`) or unquoted token text. Often encoded as ISO-8859-1 / Latin-1 or UTF-8 depending on the server.
3. **Final Redirected URL Path (Post-Redirect):**
   * If `https://example.com/get?id=12` returns `302 Found` to `https://cdn.example.com/builds/tool-v4.2.0.dmg?sig=abc&exp=123`, strip the query string (`?...`) and fragment (`#...`), percent-decode the path safely, and extract the final path segment (`tool-v4.2.0.dmg`).
4. **Original Request URL Path:**
   * Used when there is no `Content-Disposition` header and no redirect to a more descriptive path.
5. **Stream / Playlist / Page Metadata:**
   * For HLS/DASH or media captures, titles or stream names may come from playlist metadata, HTML `<title>` / media attributes, or fallback naming rules.
6. **Fallback Base Name + `Content-Type` Extension Inference:**
   * If the path is empty or ends with `/` (e.g., `https://api.example.com/report/download`), use a fallback stem (e.g., `download` or `file`) and append an extension inferred from `Content-Type` (strip parameters like `; charset=utf-8`), such as:
     * `application/pdf` → `.pdf`
     * `application/zip` → `.zip`
     * `application/json` → `.json`
     * `text/csv` → `.csv`
     * `image/jpeg` → `.jpg`
     * `video/mp4` → `.mp4`
     * `application/octet-stream` → no assumed extension (or `.bin` if desired)

### 3.2 Sanitization & Collision Handling
Once a candidate filename is extracted:

* **Strip Path Traversal & Directory Components:** Extract only the base filename after splitting on both `/` and `\`. Reject or strip `.` and `..` so a header like `../../Windows/System32/evil.exe` can never escape the destination folder.
* **Sanitize Illegal & Control Characters:** Remove or replace characters forbidden by filesystems (especially Windows NTFS: `<`, `>`, `:`, `"`, `/`, `\`, `|`, `?`, `*`), ASCII control characters (`0x00–0x1F`, `0x7F`), and leading/trailing spaces or trailing dots (`.`). Also guard against reserved Windows device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, including with extensions like `CON.txt`).
* **Handle Missing or Double/Odd Extensions:** If a server sends `filename="archive"` with `Content-Type: application/gzip`, appending `.gz` when no extension is present helps the OS and category router identify the file.
* **Resolve Duplicate Filenames:**
  * If a destination file already exists and is **not** an active/resumable part of the current job, generate a unique name by inserting a counter before the extension: `report.pdf` → `report (1).pdf` → `report (2).pdf` (for multi-part extensions like `.tar.gz`, split cleanly before `.tar.gz` so it becomes `archive (1).tar.gz`).

---

## 4. Blueprint: Building an Alternative with a Python Download Engine

Using **Python** for the download engine gives you rapid development, rich networking/async/threading libraries, clean SQLite integration, and easy subprocess orchestration (e.g., `ffmpeg` for media streams).

### 4.1 Recommended Python Tech Stack
* **HTTP & Async/Concurrent Networking:** `httpx` (supports HTTP/1.1, HTTP/2, timeouts, proxies, streaming) or `aiohttp` / `requests` + `urllib3` pool managers. Using `httpx` (async or threaded workers) or `requests.Session` per worker thread with `urllib3` connection pooling is straightforward and rock-solid.
* **Concurrency Model:**
  * **ThreadPool / Asyncio Tasks for I/O:** Network reads and disk writes are I/O-bound, making `asyncio` or a `ThreadPoolExecutor` ideal. A hybrid `asyncio` coordinator + bounded worker pool (or dedicated worker threads per active segment) gives fine-grained control over pause/resume, dynamic chunk splitting, and token-bucket rate limiting.
* **Persistence:** Built-in `sqlite3` (with WAL mode enabled for concurrent reads from UI/CLI and writes from the engine) plus `.part` files or pre-allocated target files.
* **CLI / Daemon / API:** `typer` or `argparse` for CLI, `fastapi` + `uvicorn` (bound strictly to `127.0.0.1` with a session/auth token) for local IPC with a desktop UI (Tauri, Electron, PySide6/PyQt, or Textual) and the browser Native Messaging host.
* **Media Streams (Optional):** `m3u8` / `pycryptodome` / `ffmpeg` subprocesses for HLS/DASH playlist parsing, decryption, and muxing.

### 4.2 System Architecture

```text
+-------------------------------------------------------------------+
| Browser Extension (Chrome/Edge/Firefox)                          |
|  - Intercepts downloads & media streams                           |
|  - Captures URL, Cookies, Referer, User-Agent                     |
+---------------------------------+---------------------------------+
                                  | Native Messaging (JSON over stdin/stdout)
                                  v
+-------------------------------------------------------------------+
| Desktop UI / CLI / Local Control API (FastAPI on 127.0.0.1)       |
|  - Add/pause/resume/cancel jobs, manage queues & categories       |
|  - Streams live progress, speeds, and segment states to UI        |
+---------------------------------+---------------------------------+
                                  | Internal Engine Commands & Events
                                  v
+-------------------------------------------------------------------+
| Python Download Engine                                            |
|  +-----------------------+  +----------------------------------+  |
|  | Queue & Scheduler     |  | Dynamic Segment Coordinator      |  |
|  | - Concurrency limits  |  | - Capability probe (HEAD/Range)  |  |
|  | - Speed limiter       |  | - Midpoint chunk splitting       |  |
|  | - Time windows/hooks  |  | - Retry & 206/200 validation     |  |
|  +-----------+-----------+  +----------------+-----------------+  |
|              |                               |                    |
|              v                               v                    |
|  +-----------------------+  +----------------------------------+  |
|  | Filename Resolver &   |  | Storage & State Manager          |  |
|  | Category Router       |  | - SQLite (WAL) job/chunk state   |  |
|  | - RFC 5987/8187       |  | - Offset writes & atomic rename  |  |
|  | - Sanitizer & dedup   |  | - Hash & AV post-processing      |  |
|  +-----------------------+  +----------------------------------+  |
+-------------------------------------------------------------------+
```

### 4.3 Core Data Model (SQLite Schema Sketch)

```sql
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    effective_url TEXT,
    filename TEXT NOT NULL,
    dest_dir TEXT NOT NULL,
    temp_path TEXT NOT NULL,
    category TEXT DEFAULT 'General',
    queue_name TEXT DEFAULT 'Default',
    status TEXT NOT NULL, -- queued, probing, downloading, paused, completed, failed, cancelled
    total_size INTEGER, -- NULL if unknown
    supports_ranges INTEGER DEFAULT 0,
    etag TEXT,
    last_modified TEXT,
    headers_json TEXT, -- Cookie, Referer, User-Agent, custom auth
    max_connections INTEGER DEFAULT 8,
    bytes_downloaded INTEGER DEFAULT 0,
    error_message TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    download_id TEXT NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
    start_byte INTEGER NOT NULL,
    end_byte INTEGER NOT NULL, -- inclusive
    current_byte INTEGER NOT NULL,
    status TEXT NOT NULL, -- pending, active, completed, failed
    worker_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_segments_download ON segments(download_id, status);
CREATE INDEX IF NOT EXISTS idx_downloads_queue_status ON downloads(queue_name, status);
```

### 4.4 Step-by-Step Build Plan

#### Phase 1: Single-Stream Engine, Filename Resolver & SQLite State
1. **HTTP Client & Header Forwarding:** Build a session/client wrapper that follows redirects, applies custom headers (`User-Agent`, `Referer`, `Cookie`, `Authorization`), configures timeouts, and surfaces the final response URL and headers.
2. **Filename Resolution Module:**
   * Parse `Content-Disposition` using regex/header parsing that extracts `filename*` (decoding `charset'lang'encoded`) before `filename` (unquoting and unescaping).
   * Fall back to the basename of the redirected URL path, then the original URL path, then a fallback name plus `mimetypes.guess_extension(content_type.split(";")[0].strip())`.
   * Run path-traversal stripping, character sanitization, Windows reserved-name checks, and duplicate-file numbering (`name (1).ext`).
3. **Resumable Single-Stream Mode:** Save chunks to `temp_path` and persist `bytes_downloaded` in SQLite so pausing and restarting resumes cleanly via `Range: bytes=<offset>-` when supported.

#### Phase 2: Dynamic Multi-Connection Segmentation
1. **Range Probe:** Check `Accept-Ranges` and `Content-Length`. If `Accept-Ranges: bytes` is absent or unclear, test a `Range: bytes=0-0` request and confirm HTTP `206` plus a valid `Content-Range` header before enabling multi-connection mode.
2. **Segment Allocation & Midpoint Splitting:**
   * Create initial segments across `min(max_connections, optimal_initial_chunks)` slices.
   * Periodically (and whenever a worker finishes its assigned segment), inspect remaining bytes across all `pending` and `active` segments.
   * If `active_workers < max_connections` and the largest remaining un-downloaded span exceeds `MIN_SPLIT_BYTES` (e.g., `1024 * 1024` = 1 MB), split that span at its midpoint: shrink the existing segment's `end_byte` to `mid` and insert a new segment `[mid + 1, old_end]`, then spawn a worker for the new segment.
3. **Safe Disk Writes & Atomic Finalization:**
   * Pre-allocate or seek to `current_byte` when writing blocks so parallel segments never collide.
   * On completion of all segments, verify `bytes_downloaded == total_size` (and optional checksum), close handles, and atomically move/rename `temp_path` to `<dest_dir>/<final_filename>`.

#### Phase 3: Queues, Bandwidth Throttling & Scheduler
1. **Rate Limiter:** Implement an async/thread-safe **token-bucket limiter** shared across workers for global speed limits, plus per-job/per-queue caps and hourly/daily quota tracking.
2. **Queue Manager & Scheduler:** Run a background scheduler loop that starts queued jobs up to each queue's concurrency limit, respects scheduled start/stop windows and periodic sync intervals, and triggers post-queue actions (e.g., platform-specific sleep/shutdown commands after confirmation/grace delay).

#### Phase 4: Browser Extension, Native Messaging & Media Streams
1. **Native Messaging Host:** Implement a small Python script reading 4-byte little-endian length-prefixed JSON messages from `sys.stdin.buffer` and writing responses to `sys.stdout.buffer`, forwarding intercepted download URLs, cookies, referrers, and user agents to the local Python engine API.
2. **Category Rules:** Match completed filenames/URLs against ordered rules (extensions, MIME types, domain patterns, size thresholds) to route files into target folders.
3. **HLS / DASH / Media Support (Optional):** Parse `.m3u8` / `.mpd` manifests, fetch segments concurrently with retry handling, decrypt if needed, and invoke `ffmpeg` to remux into `.mp4` / `.mkv` / `.mp3`.

### 4.5 Critical Edge Cases to Handle in Python
* **Server Ignores `Range` (`200 OK` instead of `206`):** If a worker requests `Range: bytes=5000-9999` and receives `200 OK`, do **not** write from byte `5000`—either treat the response as a full-file stream if starting at `0`, or fall back to single-connection mode.
* **Signed / Expiring URLs:** Cloud storage URLs (S3, GCS, CDNs) often expire mid-download and return `403 Forbidden` or `410 Gone` on resume. Allow updating the job's `url` in SQLite while keeping `segments` intact so the user can refresh a link and continue from existing byte offsets.
* **File Changed Upstream (`416 Range Not Satisfiable` or `ETag` mismatch):** Handle `416` gracefully (e.g., if `bytes_downloaded >= total_size`, finalize; if the remote file shrank or changed, prompt/restart cleanly).
* **Disk Space & Permissions:** Check `shutil.disk_usage(temp_dir)` and `shutil.disk_usage(dest_dir)` before starting large downloads, and handle locked destination files cleanly during final rename.
* **Thread/Task Cancellation & Clean Shutdown:** Ensure `SIGTERM`/`SIGINT` and user "Pause" commands cleanly cancel active HTTP streams, flush buffers, and mark interrupted segments accurately before exiting.
```

### `idm_architecture_python_alternative_blueprint_expanded.md`

```markdown
# Comprehensive Guide: How Internet Download Manager Works & Building a Python-Powered Alternative

**Expanded edition.** This version keeps the structure of the original blueprint and adds protocol-level detail, algorithms with working Python code, full data models, a browser-extension and native-messaging implementation, a test strategy, a threat model, performance tuning, packaging, a phased roadmap with acceptance criteria, and appendices.

**Internet Download Manager (IDM)** accelerates, resumes, schedules, and organizes file transfers over HTTP, HTTPS, FTP, and media streaming protocols by pairing a multi-connection transfer engine with browser extensions, persistent transfer state, and rule-based file routing.

---

## Table of Contents

0. [Scope, Assumptions & Responsible-Use Notes](#0-scope-assumptions--responsible-use-notes)
1. [Deep Dive: How Internet Download Manager Works](#1-deep-dive-how-internet-download-manager-works)
2. [Full Feature Set & Configuration Reference](#2-full-feature-set--configuration-reference)
3. [How Servers Send Filenames & How Naming Resolution Works](#3-how-servers-send-filenames--how-naming-resolution-works)
4. [Blueprint: Building an Alternative with a Python Download Engine](#4-blueprint-building-an-alternative-with-a-python-download-engine)
5. [Critical Edge Cases & Failure Handling Matrix](#5-critical-edge-cases--failure-handling-matrix)
6. [Testing Strategy](#6-testing-strategy)
7. [Security & Privacy Threat Model](#7-security--privacy-threat-model)
8. [Performance Engineering & Tuning](#8-performance-engineering--tuning)
9. [Packaging, Distribution & Operations](#9-packaging-distribution--operations)
10. [Phased Roadmap with Acceptance Criteria](#10-phased-roadmap-with-acceptance-criteria)
- [Appendix A: HTTP Status & Header Handling Matrix](#appendix-a-http-status--header-handling-matrix)
- [Appendix B: Sample Configuration File](#appendix-b-sample-configuration-file)
- [Appendix C: Extension to MIME to Category Reference](#appendix-c-extension--mime--category-reference)
- [Appendix D: Glossary](#appendix-d-glossary)
- [Appendix E: Standards & Reference Reading](#appendix-e-standards--reference-reading)

---

## 0. Scope, Assumptions & Responsible-Use Notes

### 0.1 What this document is (and is not)

* **IDM is closed-source, proprietary software.** The behaviors described in Section 1 and 2 are drawn from IDM's public documentation, observed behavior, and the well-understood design of multi-connection download accelerators in general. Where something is a *typical design choice* rather than a confirmed IDM internal, this document says "typically" or "engines commonly". Treat Sections 1-3 as a model of how such a tool works, not as a reverse-engineered specification.
* **The blueprint (Sections 4-10) is a clean-room design.** Nothing here requires copying IDM code, assets, UI, trademarks, or license/registration mechanisms. Name your product something distinct.
* **Target audience:** an engineer who is comfortable with Python, asyncio or threads, HTTP, and SQLite, and who wants an implementation-ready plan.

### 0.2 Responsible-use boundaries

A download manager is a neutral tool, but several adjacent features raise legal and ethical questions. Decide your policy up front:

| Area | Guidance |
| :--- | :--- |
| **DRM-protected streams** (Widevine, PlayReady, FairPlay, protected HLS/DASH) | Out of scope. Do not implement decryption of DRM-protected content or license-server interaction. Plain AES-128 HLS where the key is served openly to any client is a normal part of the HLS spec and is fine to support. |
| **Terms of service** | Some sites forbid automated or accelerated downloads. Provide per-host connection caps and honor `429` / `Retry-After`. |
| **robots.txt for the Site Grabber** | Honor it by default for crawls (not for a user's explicit single-file download). Make "ignore robots.txt" an explicit, logged, per-job opt-in, not a default. |
| **Politeness / abuse** | Cap default connections per host (8 is a sensible default, 16-32 is "power user"), add per-host request-rate limits to the spider, and back off on `429`/`503`. |
| **Copyright** | The tool should not encourage or help bypass paywalls or access controls. Keep marketing and UI language neutral. |
| **Licensing & registration** | Do not build or distribute anything that patches, cracks, or emulates another product's licensing. |
| **Privacy** | Captured cookies and `Authorization` headers are credentials. Treat them as secrets (Section 7). |

### 0.3 Terminology used throughout

* **Job / Download:** one logical file transfer with its own URL, destination, and state.
* **Segment (a.k.a. chunk, slice, part):** a contiguous inclusive byte range `[start, end]` of the target file, fetched by exactly one HTTP request at a time.
* **Worker / Connection:** an async task or thread that owns one HTTP connection at a time and repeatedly acquires segments.
* **Watermark:** for a segment, the offset of the first byte *not yet durably written* (`written`). Everything in `[start, written)` is safely on disk.
* **Probe:** the initial metadata-gathering request(s) that decide whether multi-connection mode is possible.

---

## 1. Deep Dive: How Internet Download Manager Works

### 1.1 HTTP Primitives a Download Manager Depends On

Everything an accelerator does is built from a small set of HTTP features. Know them precisely; most real-world bugs come from misreading one of these.

| Mechanism | What it is | How the engine uses it | Common gotcha |
| :--- | :--- | :--- | :--- |
| `Range: bytes=a-b` | Request header asking for an inclusive byte range | Fetch a segment; `bytes=a-` means "from a to end" | Ranges are **inclusive**: `bytes=0-0` is one byte, and a 100-byte file is `0-99` |
| `206 Partial Content` | Success status for a ranged request | Confirms the server honored the range | A server may reply `200` (ignored Range) and send the *entire* file |
| `Content-Range: bytes a-b/total` | Response header describing the slice returned | Verify `a` equals the requested start; learn `total` | `total` may be `*` (unknown); `a-b` may be *shorter* than requested |
| `Accept-Ranges: bytes` | Server advertises range support | Hint to enable segmentation | Absent does **not** prove unsupported; `none` is an explicit "no" |
| `Content-Length` | Size of the *response body* | Total size on a normal `200`; slice size on a `206` | On a `206` it is the slice length, not the file size. Use `Content-Range` for the total |
| `If-Range: <strong ETag \| HTTP-date>` | Conditional range | Make "give me the rest" safe: if the file changed the server returns `200` with the whole new file instead of a stale-mismatched slice | Only **strong** validators (not `W/"..."` weak ETags) are valid for `If-Range` |
| `ETag` / `Last-Modified` | Validators | Detect that a file changed between pause and resume | Many CDNs send weak or per-edge ETags that differ between edges |
| `Content-Encoding: gzip` | Representation is compressed | Rare for large downloads | Ranges apply to the *encoded* bytes. Send `Accept-Encoding: identity` and read **raw** bytes so what you store is what the server sent |
| `Transfer-Encoding: chunked` | Streamed body with no length | Forces single-stream, unknown-size mode | There is no `Content-Length`, so no progress percentage and no ranges |
| `Content-Disposition` | Suggests filename and attachment/inline | Filename resolution (Section 3) | Encoding varies wildly between servers |
| `Location` + `301/302/303/307/308` | Redirects | Follow to the effective URL; record it | Signed redirect targets expire; record the *original* URL too so you can re-resolve |
| `Retry-After` | Seconds or HTTP-date | Honor on `429`/`503` | Don't hammer; add jitter |
| `Digest` / `Repr-Digest` / `Content-MD5` | Integrity hints | Optional post-download verification | Rarely present; never rely on them |

### 1.2 Connection Multiplexing & Dynamic File Segmentation

Standard web browsers generally fetch a file over a single connection (or a small number for resumable parallel downloading in some modern browsers). Many origin servers or CDNs cap bandwidth per connection rather than per client IP or session. IDM overcomes per-connection throttling and improves throughput on high-latency or lossy links through **dynamic segmentation**.

#### 1.2.1 Why multiple connections help (and when they don't)

Multiple connections help when:

1. **The server or CDN throttles per connection** (a common product tier or fairness mechanism).
2. **A single TCP flow cannot fill the pipe.** TCP throughput is bounded roughly by `window / RTT`. On a high bandwidth-delay-product path (for example 300 Mbit/s at 150 ms RTT needs ~5.6 MB in flight), one connection with a modest window or recurring loss recovery underperforms. N connections have N independent congestion windows.
3. **Loss is bursty.** One loss event halves one connection's window, not all of them.
4. **Per-connection TLS/server CPU limits** exist on the origin.

Multiple connections do **not** help (and can hurt) when:

* The **local link is already saturated** by one connection.
* The server enforces a **per-IP aggregate cap**, so N connections each get 1/N.
* The server **limits concurrent connections** per IP and answers `429`/`503`/resets.
* You are on **HTTP/2** to a single origin, where multiple streams share one TCP connection (see 1.4).
* The disk is the bottleneck (spinning disk with random writes from many segments).

This is why a good engine measures and adapts instead of blindly opening the maximum (Section 4.8.3, adaptive connection count).

#### 1.2.2 Capability & Metadata Probing

1. **Capability & Metadata Probing:**
   * Before committing to parallel slices, the engine inspects response headers (`Content-Length`, `Accept-Ranges`, `Content-Disposition`, `Content-Type`, `ETag`, `Last-Modified`).
   * Because some servers do not return accurate headers on `HEAD` requests (or block `HEAD`, or return `405`), engines often fall back to a `GET` request with `Range: bytes=0-0` (or `bytes=0-1023`) to verify whether the server responds with `206 Partial Content` and a valid `Content-Range` header (e.g., `Content-Range: bytes 0-0/52428800`).
   * Some engines skip `HEAD` entirely and go straight to the ranged `GET`, because it answers *both* "is this a range-capable server?" and "what is the total size?" in a single round trip, while also following redirects and surfacing `Content-Disposition`.

**Probe decision tree**

```text
START
  |
  v
GET (Range: bytes=0-0, Accept-Encoding: identity) [follow redirects, stream, do not read body]
  |
  +-- 206 + valid Content-Range "bytes 0-0/N"  --> total=N, ranges=YES  --> MULTI-CONNECTION
  |
  +-- 200 (Range ignored)
  |      +-- Content-Length present --> total=CL, ranges=NO  --> SINGLE STREAM (known size)
  |      +-- no Content-Length       --> total=None          --> SINGLE STREAM (unknown size)
  |
  +-- 416 --> (empty or zero-length resource?) retry without Range; if size==0, create empty file
  |
  +-- 401/407 --> needs credentials / proxy auth --> prompt or fail with actionable error
  +-- 403/410 --> expired/forbidden link        --> mark NEEDS_REFRESH
  +-- 404      --> fatal
  +-- 429/5xx  --> retry with backoff, honor Retry-After
  +-- 3xx loop (too many redirects) --> fatal after N (e.g. 20)
```

> **Important:** close the probe response without reading the body when you got `200` with a huge body, or you will accidentally start downloading the whole file twice. In `httpx`, use `client.stream(...)` and exit the context early.

#### 1.2.3 Worker Pool & Byte-Range Slices

2. **Worker Pool & Byte-Range Slices:**
   * When byte ranges are supported and `Content-Length` is known, the file `[0, total_size - 1]` is partitioned across active connections.
   * Each worker sends an HTTP request with `Range: bytes=<start>-<end>` and writes received bytes at offset `<start>` in the target/temporary storage.

**Initial segment count heuristic**

Do not always create `max_connections` segments. Tiny files are slower with parallelism because setup cost dominates:

```text
setup_cost  ≈ TCP handshake (1 RTT) + TLS handshake (1-2 RTT) + request/first-byte (1 RTT)
            ≈ 3-4 RTT      (e.g. 100 ms RTT -> 300-400 ms)

A segment is worth its own connection only if it takes much longer than setup_cost to transfer:
    segment_bytes  >=  K * per_connection_throughput * setup_cost       (K ≈ 5-10)

Example: 5 MB/s per connection, 350 ms setup, K=8  ->  min useful segment ≈ 14 MB
Example: 50 MB/s per connection (fast CDN), 80 ms setup, K=8 -> ≈ 32 MB
```

Practical defaults:

| File size | Initial connections |
| :--- | :--- |
| `< 1 MiB` | 1 (never split) |
| `1 - 8 MiB` | 2-4 |
| `8 - 64 MiB` | up to configured max (commonly 8) |
| `> 64 MiB` | configured max, with dynamic splitting once workers free up |

#### 1.2.4 Dynamic Splitting (Work Stealing / Midpoint Splitting)

3. **Dynamic Splitting (Work Stealing / Midpoint Splitting):**
   * Static slicing suffers from the "straggler problem": if 7 of 8 connections finish early and 1 slow connection still holds a large remaining chunk, 7 workers sit idle.
   * Dynamic segmentation monitors remaining byte intervals across active tasks. When a worker finishes or when a large un-downloaded span remains, the coordinator splits the largest remaining span at its midpoint (subject to a minimum split threshold, such as 256 KB-1 MB, so tiny slices do not waste HTTP/TLS overhead) and assigns the second half to a free or newly spawned worker up to the configured max connection limit.

**Worked example (8 workers, 800 MiB file, one slow connection)**

```text
t=0     seg0[0..99]  seg1[100..199] ... seg7[700..799]     (MiB, 8 workers busy)
t=40s   workers 0-6 finish; worker 7 has ~70 MiB left on seg7 (slow origin edge)
t=40s   free worker steals: remaining(seg7) = 70 MiB >= 2*MIN_SPLIT
        mid = pos7 + 35  -> seg7 shrinks to [..mid-1], new seg8 = [mid..799]
t=48s   (35 MiB each at similar speed) both finish -> job completes ~25 s sooner
        than waiting on the straggler alone
```

**Invariants the splitter must preserve** (assert these in tests):

1. Segments are **disjoint** and their union is exactly `[0, total-1]`.
2. For every segment, `start <= written <= pos <= end + 1`.
3. A split never creates a segment smaller than `MIN_SPLIT` and never takes bytes the owner has already claimed (`pos`).
4. The sum of `(end - written + 1)` over incomplete segments equals bytes remaining.

Variants worth knowing:

* **Midpoint split** (simple, robust, used in the reference code below).
* **Proportional split** (give the new worker a share proportional to measured speeds, so a fast worker takes more of the straggler's remaining span).
* **Tail-end splitting** (only split when the number of busy workers drops below max, avoiding fragmentation early in the job).
* **Speculative duplicate fetch** (at the very tail, let two workers race the last few MB and keep whichever finishes first). This costs bandwidth but cuts tail latency. Rarely worth it for home users.

#### 1.2.5 Connection Reuse, Fallback & Validation

4. **Connection Reuse, Fallback & Validation:**
   * Persistent connections (`Keep-Alive` / HTTP/2 multiplexing) reduce TCP/TLS handshake overhead across retries and new segments.
   * If a server ignores `Range` and returns `200 OK` instead of `206 Partial Content`, the engine must detect the status code mismatch immediately so it does not overwrite or misalign byte offsets.
   * If `Accept-Ranges` is `none` or `Content-Length` is absent (e.g., live or unbuffered `Transfer-Encoding: chunked` streams), the engine degrades gracefully to a single sequential stream.

**Per-response validation checklist (run on every ranged response, not only the first)**

```text
[ ] status == 206                                  (else RangeIgnored)
[ ] Content-Range present and parses               (else ProtocolError)
[ ] Content-Range.start == requested start         (else ProtocolError / misaligned)
[ ] Content-Range.total == job.total_size          (else FileChanged)
[ ] ETag (strong) == job.etag  OR  Last-Modified == job.last_modified   (else FileChanged)
[ ] no Content-Encoding other than identity        (else decode policy decision)
[ ] bytes received never exceeds (end - start + 1) (truncate; cancel stream if exceeded)
```

### 1.3 Connection Management: HTTP/1.1 vs HTTP/2 and Other Realities

* **Prefer HTTP/1.1 for segmented downloads.** HTTP/2 multiplexes many streams over *one* TCP connection. If the bottleneck is a per-TCP-connection throttle or a single congestion window, N streams on one connection do not give you N times the throughput. For acceleration, you generally want N distinct TCP connections, which means HTTP/1.1 (or forcing separate HTTP/2 connections, which most client libraries do not offer). Keep HTTP/2 for small API calls and metadata, not for bulk segments.
* **Keep-Alive reuse:** After a worker finishes a segment, reuse the same connection for the next segment on the same host. This saves handshakes. Size your connection pool to `max_connections` per host (`httpx.Limits(max_connections=N, max_keepalive_connections=N)`).
* **DNS:** Cache resolution for the job's lifetime to avoid per-segment DNS latency and to keep all connections hitting the same edge. (Some CDNs return multiple IPs; the OS picks per connection. Pinning to one IP can help or hurt depending on the CDN.)
* **IPv4/IPv6 "Happy Eyeballs":** Let the OS/library race address families. A broken IPv6 path otherwise stalls the first connection for seconds.
* **Per-host connection caps:** Servers often reject more than N connections from one IP. Treat a burst of `429`, `503`, or TCP resets right after you scale up as a signal to scale **down** and remember the lower cap for that host.
* **Timeouts, as separate concerns:**
  * *connect* (TCP) - 10-15 s
  * *TLS handshake* - 10-15 s
  * *read* (gap between chunks) - 20-60 s; this is a **stall detector**, not a total timeout
  * *total* - normally **none** for large downloads
* **Stall detection:** If a worker's rolling throughput falls below a floor (for example `< 1 KiB/s` for 30 s) while others progress, abort that request and retry on a fresh connection. A stuck TCP connection to a bad edge node is common.

### 1.4 Resume, Crash Recovery & File Assembly

* **Persistent Segment Map:** Every download job maintains a map of byte intervals (`[start, end]`, `bytes_written`, `state`: pending / active / completed / failed) alongside request metadata (effective URL after redirects, headers/cookies/auth, file size, validators like `ETag`/`Last-Modified`, target path, and category).
* **Resuming After Pause or Disconnect:** When resumed, only uncompleted byte intervals are queued as new `Range` requests. Any partial/in-flight byte range that was interrupted mid-packet is safely re-requested from its last persisted contiguous offset.
* **Validator Awareness:** If a remote file changed while paused (e.g., `ETag` or `Last-Modified` changed, or `Content-Length` differs), a robust download manager warns the user or restarts cleanly rather than stitching mismatched bytes from two versions of a file.
* **Temp Storage & Finalization:** Engines either pre-allocate a single `.part`/`.dm` file (or sparse file) and write at exact byte offsets, or write per-segment temporary files and concatenate/verify them into the final destination file upon completion, followed by optional hash verification (MD5, SHA-1, SHA-256) and antivirus scanning.

#### 1.4.1 Single pre-allocated file vs per-segment files

| Aspect | Single pre-allocated `.part` file (offset writes) | Per-segment temp files + concatenation |
| :--- | :--- | :--- |
| Final assembly cost | None (rename) | Extra full read/write pass (can double disk I/O on huge files) |
| Disk space during download | `total_size` immediately (or sparse) | Roughly `total_size` (plus brief duplication while concatenating) |
| Dynamic splitting | Trivial (just different offsets) | Needs new temp files; complicates bookkeeping |
| Crash recovery | Needs a durable progress map (segment table) | Each file's size *is* its progress (simple) |
| Early failure detection of "disk too small" | Immediate if you pre-allocate | Late |
| Fragmentation | Pre-allocation helps contiguity | More small files |
| Preview while downloading (e.g., media) | Possible for the first contiguous region | Awkward |

**Recommendation:** single pre-allocated file with a segment table in SQLite. It is faster at completion and simpler to split dynamically.

#### 1.4.2 Crash-consistent progress tracking

The classic bug: the database says "bytes 0-9,999,999 done", but the OS had not flushed those bytes to disk when power was lost, so the resumed file has a hole of zeros that is silently accepted.

Ordering rule (write-ahead for data, not for metadata):

```text
1. write bytes to file                (OS page cache)
2. flush + fsync the file             (bytes are durable)           <- every N seconds, not per chunk
3. update segment.written in SQLite   (commit)                      <- only AFTER step 2
On crash: DB watermark <= durable data, so resume re-downloads at most the un-checkpointed tail.
```

Checkpoint every **1-5 seconds** and always on pause, completion, and shutdown. Per-chunk `fsync` would destroy throughput.

Additional crash-consistency measures:

* Store `schema_version` and a `generation` counter per job so a half-written migration or stale UI view cannot overwrite newer state.
* On startup, treat jobs in `downloading`/`probing` as `interrupted` and reconcile: stat the `.part` file, verify its size equals `total_size` (if pre-allocated) and each segment's `written` is within bounds.
* Optional **integrity spot-check on resume:** re-hash the last few MB before each segment watermark against a stored rolling checksum, or simply re-download the last 64 KiB of each segment to defend against torn writes.

#### 1.4.3 Resume validation flow

```text
resume(job):
  1. Send conditional probe (Range: bytes=0-0 with If-Range or compare headers).
  2. Compare: total_size, strong ETag, Last-Modified.
     - All match            -> continue with pending segments (add If-Range on each request)
     - Size differs         -> FileChanged: warn / restart from zero
     - ETag differs only    -> likely CDN edge variance: if size & Last-Modified match,
                               ask or continue with a "weak match" flag
     - 403/410              -> NEEDS_REFRESH (expired signed URL): ask for a fresh URL, keep segments
     - 416                  -> if bytes_downloaded >= total_size: finalize; else FileChanged
  3. Reset segments in state `active` back to `pending` with pos = written.
```

### 1.5 Integrity, Verification & Post-Processing

* **Size check:** `sum(segment bytes) == total_size` and the on-disk size equals `total_size`.
* **Cryptographic hash:** compute MD5/SHA-1/SHA-256/SHA-512 after assembly (parallel segments make a single rolling hash awkward). Stream the file in 1-4 MiB blocks. Compare to a user-supplied hash, a sidecar file (`.sha256`, `SHA256SUMS`), or response headers (`Repr-Digest`, `Digest`, `Content-MD5` where present).
* **Archive sanity tests:** optional `zipfile.testzip()`, `tarfile` header read, or `7z t` to catch corrupt archives early.
* **Antivirus hand-off:** invoke the configured scanner with the final path; quarantine on non-zero exit code. Never execute downloaded content as a "post-action" by default.
* **Mark-of-the-Web (Windows):** write the `Zone.Identifier` alternate data stream (`ZoneId=3` plus `HostUrl`/`ReferrerUrl`) so SmartScreen/Office protected view apply. On macOS set `com.apple.quarantine`. This is expected behavior for downloaded files and a security best practice.
* **Post-download actions:** open file, show in folder, run a user-defined command (with strict argument escaping), move to category folder, notify, queue-level power action.

### 1.6 Authentication, Cookies, Redirects & Proxies

* **Cookies:** a browser's session cookie is often what makes a download URL work. Prefer importing cookies into a proper **cookie jar** (with domain, path, `Secure`, expiry) rather than forwarding one static `Cookie:` string. A static string will be wrongly sent to a *different* host after a cross-origin redirect.
* **Cross-origin redirects:** strip `Authorization` and `Cookie` when the redirect crosses origin (scheme+host+port). `httpx` strips `Authorization` on cross-origin redirects, but you must still manage `Cookie` and custom headers yourself.
* **Referer:** many hosts check it (hotlink protection). Forward the page URL captured by the extension.
* **Authentication schemes:** Basic and Digest are built into `httpx`; NTLM and Kerberos/Negotiate require extra packages (for example `httpx-ntlm`, or `requests-ntlm` / `requests-kerberos` if you use `requests`). Verify package maintenance status before adopting.
* **Proxies:** HTTP/HTTPS proxies via `proxy=`; SOCKS via the `httpx[socks]` extra; honor system proxy settings (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, or Windows registry/PAC). Provide a bypass list. Proxy credentials are secrets (Section 7).
* **Client certificates / custom CA:** optional `verify=` path and `cert=` tuple for enterprise setups. Never silently disable TLS verification; if you offer "ignore certificate errors", make it a per-job, loudly labeled option.

### 1.7 Other Protocols

| Protocol | Python approach | Segmentation notes |
| :--- | :--- | :--- |
| **HTTP/HTTPS** | `httpx` / `aiohttp` | Range requests |
| **FTP / FTPS** | `ftplib` (threaded) or `aioftp` | Resume and segmentation via `REST <offset>` on separate control+data connections; many servers cap connections per IP (often 2-5) |
| **SFTP** | `asyncssh` or `paramiko` | Random-access reads (`pread`) on one SSH session; multiple SFTP channels allow parallelism |
| **Metalink / mirrors** | Parse `.meta4`/`.metalink` | Multi-source download (different URLs for the same file) is a natural extension of the same segment scheduler |
| **BitTorrent / magnet** | Out of scope (use `libtorrent` bindings if desired) | Different engine entirely |

### 1.8 Browser Integration & Media Stream Detection

* **Download Interception:** A browser extension (WebExtensions API for Chromium/Edge/Brave/Opera and Firefox) listens to download creation/requests, captures context that raw URLs lack (such as session `Cookie` headers, `Referer`, `User-Agent`, and POST/auth context where permitted), and forwards the job to the desktop app via a **Native Messaging host**.
* **Bypass Mechanisms:** Users typically have quick toggles (modifier keys like `Alt` or context-menu actions or extension popups) to let the browser handle a file natively when desired.
* **Media & Stream Sniffing:** Extensions inspect media elements, network responses, and streaming manifests:
  * **Progressive Media:** Direct `.mp4`, `.webm`, `.mkv`, `.mp3`, `.flac`, etc.
  * **Segmented / Adaptive Streams:** HLS (`.m3u8` master/media playlists with `.ts`/`.m4s` segments and optional AES-128 encryption keys) and MPEG-DASH (`.mpd` manifests with initialization and media segments).

#### 1.8.1 Capture paths in detail

| Capture path | Browser API | Gives you | Limitations |
| :--- | :--- | :--- | :--- |
| Download started | `chrome.downloads.onCreated` | `url`, `finalUrl`, `referrer`, `filename`, `mime`, `fileSize` | The browser has *already started* the download; you must `cancel()` and `erase()` it quickly |
| Filename determination | `chrome.downloads.onDeterminingFilename` (Chromium) | Chance to see the browser's chosen name | Only one extension may suggest; not in Firefox |
| Response headers | `chrome.webRequest.onHeadersReceived` (observe) | `Content-Disposition`, `Content-Type`, `Content-Length`, `Set-Cookie` | In Manifest V3, *blocking* webRequest is restricted for normal extensions; observational use remains available. Use `extraInfoSpec: ["responseHeaders", "extraHeaders"]` where needed |
| Request headers | `chrome.webRequest.onBeforeSendHeaders` (observe) | Exact `Cookie`, `Referer`, `User-Agent`, `Authorization` the browser sent | Requires host permissions; treat output as secret |
| Cookies | `chrome.cookies.getAll({url})` | Full cookie objects with domain/path/expiry/flags | Needs `cookies` permission and host access |
| Context menu | `chrome.contextMenus` | "Download with ..." for a link or media element | User-initiated only |
| Link/media scraping | Content script (DOM) | "Download all links", `<video>`/`<audio>`/`<source>` URLs | `blob:` URLs and MSE streams are not downloadable by URL; sniff the network instead |
| Clipboard monitor | Desktop app | Detect copied URLs matching monitored extensions | Needs clipboard permission/OS support; must be opt-in |

#### 1.8.2 Native Messaging essentials

* The browser launches a registered **host executable** and exchanges JSON over stdin/stdout. Each message is prefixed with a **32-bit length in the platform's native byte order** (little-endian on x86/ARM in practice).
* Size limits: messages **from the host to the browser** are capped at **1 MiB**; messages **from the browser to the host** at **64 MiB**.
* The host is registered with a **manifest JSON** (name, description, `path`, `type: "stdio"`, and an allow-list: `allowed_origins` for Chromium using the extension ID, `allowed_extensions` for Firefox). On Windows the manifest location is pointed to by a registry key; on macOS/Linux it is placed in a per-browser directory (Appendix B and Section 4.9).
* **Manifest V3 service workers** are suspended when idle. A long-lived `chrome.runtime.connectNative()` port keeps the worker alive while the port is open and lets the host push events back (progress, "download added" confirmations).
* **Alternative:** the extension talks to a `http://127.0.0.1:<port>` API directly. This is simpler, but any local web page can attempt to hit the same port, so it needs a per-install secret token, strict `Host`/`Origin` checks, and no permissive CORS (Section 7). Native Messaging is safer because only the allow-listed extension can reach the host.

#### 1.8.3 Streaming media detection

* **Detection signals:** URL suffix (`.m3u8`, `.mpd`, `.mp4`, `.webm`, `.mp3`), response `Content-Type` (`application/vnd.apple.mpegurl`, `application/x-mpegURL`, `application/dash+xml`, `video/*`, `audio/*`), and manifest sniffing of the first bytes (`#EXTM3U`, `<MPD`).
* **De-noising:** discard tiny segments (`.ts`/`.m4s` pieces) by only surfacing the *manifest*; suppress ads/tracking by minimum duration or size heuristics; group by tab and page title; offer quality/variant selection.
* **HLS pipeline:** master playlist → choose variant (bandwidth/resolution) → media playlist → segment list (with `#EXT-X-MAP` init segment, optional `#EXT-X-BYTERANGE`, optional `#EXT-X-KEY` with `METHOD=AES-128`, `URI`, `IV`) → download segments concurrently → decrypt if needed → concatenate in order → remux to `.mp4`/`.mkv` with `ffmpeg -c copy`.
* **DASH pipeline:** parse the MPD (`Period` → `AdaptationSet` → `Representation`), handle `SegmentTemplate` (with `$Number$`/`$Time$`), `SegmentTimeline`, `SegmentBase`/`SegmentList`; download init + media segments for the chosen video and audio representations; mux with `ffmpeg`.
* **DRM:** if the manifest contains `ContentProtection` (Widevine/PlayReady) or HLS `METHOD=SAMPLE-AES`/`KEYFORMAT` for FairPlay, report "protected content, cannot download" rather than attempting a workaround.

### 1.9 Queues, Scheduling & Bandwidth Control (Behavioral Model)

* **Queue semantics:** each job belongs to exactly one queue. A queue has a `max_concurrent` limit, optional active time window(s), optional repeat/sync interval, and an optional *completion action*. Jobs within a queue start in priority/order sequence. "Start queue" moves eligible jobs to `downloading` up to the limit; as jobs complete, the next starts.
* **Scheduler triggers:** wall-clock start time, daily/weekly recurrence, "when network becomes available", "when idle", and "after another queue finishes".
* **Bandwidth hierarchy:** the *effective* limit for a job is the minimum permitted by every level that applies: `global → queue → job`, plus any active time-window profile (for example "08:00-18:00 limit to 2 MB/s, otherwise unlimited").
* **Quota:** track bytes per rolling period (hour/day/month) and either pause or throttle when exceeded; persist counters so restarts do not reset the quota.
* **Power actions:** at queue completion, optionally sleep/hibernate/shutdown/disconnect, always preceded by a visible cancelable countdown (for example 60 s).

### 1.10 Typical User-Facing Flows (Useful for Feature Parity Planning)

1. **Intercepted download → "Download File Info" dialog** showing resolved filename, size, resume-capability, category/destination, queue selection, "Start now / Download later / Cancel".
2. **Duplicate URL or filename detected** → "Resume / Overwrite / Rename / Skip".
3. **Progress window** with overall bar, per-segment map, speed graph, ETA, pause/resume, "limit speed", connection count.
4. **Completion notification** with "Open / Open folder / Close", checksum result, AV result.
5. **Error states** with plain-language explanations: *link expired*, *server does not support resume*, *disk full*, *file changed on server*, *authentication required*.
6. **Batch capture:** "Download all links" with filtering by extension/regex; paste a URL list; import from text.

---

## 2. Full Feature Set & Configuration Reference

### 2.1 Core Capabilities
* **Multi-Connection Acceleration:** Configurable concurrent connections per file (commonly 1 to 32) with dynamic chunk splitting.
* **Full Pause & Resume:** Survives network drops, sleep/hibernation, application restarts, and system reboots.
* **Multi-Browser Support:** Integration with Chromium-based browsers and Firefox via extension + native messaging bridge, plus "Download all links" / selection capture.
* **Multiple Queues & Scheduling:** Independent queues (e.g., Main Queue, Nightly Heavy Queue, Sync Queue) with start/stop times, periodic synchronization intervals, per-queue concurrency limits, and end-of-queue power actions (sleep, hibernate, shut down, disconnect).
* **Bandwidth Throttling & Quotas:** Global speed cap, per-download or per-queue caps, and time-window/quota throttling (e.g., full speed during off-peak hours, capped speed or byte quota during peak hours).
* **Categories & Automatic Organization:** Auto-routing completed files into directories by extension (Compressed/Archives, Documents, Music, Programs, Video, etc.), custom categories, or domain/URL rules.
* **Site Grabber / Spider:** Recursive crawling and downloading of matching files or media from a starting URL with depth limits, include/exclude wildcards or regex filters, size filters, and scheduled re-sync.
* **Authentication & Proxy Management:** HTTP/HTTPS/FTP credentials, proxy servers (HTTP/HTTPS/SOCKS), and authentication methods (Basic, Digest, NTLM, Kerberos/Negotiate).
* **Batch & Clipboard Tools:** Import URL lists from text files or clipboard, bulk rename/path editing, and export/import transfer lists.
* **UI, Themes & Localization:** Light and Dark mode support, customizable columns/toolbars, progress graphs, and multi-language interfaces.

### 2.2 Extended Capability Catalogue

Beyond the core list, a complete product usually includes the following. Each row gives a rough implementation difficulty (S = a day or two, M = about a week, L = multiple weeks) and a suggested priority (P0 = required for a usable v1, P1 = strong v1.x, P2 = later).

| # | Capability | Description | Difficulty | Priority |
| :-- | :--- | :--- | :-- | :-- |
| 1 | Single-stream resumable download | `Range: bytes=N-` resume, `.part` file, DB watermark | S | P0 |
| 2 | Multi-connection segmentation | Range probe, segment table, parallel workers | M | P0 |
| 3 | Dynamic midpoint splitting | Work stealing when workers free up | M | P0 |
| 4 | Filename resolver | RFC 6266 / 8187 parsing, sanitization, dedupe | S | P0 |
| 5 | Persistent job store | SQLite WAL, segment table, crash recovery | M | P0 |
| 6 | Retry & backoff | Per-segment retries, `Retry-After`, jitter | S | P0 |
| 7 | Pause / resume / cancel | Clean cancellation and state transitions | S | P0 |
| 8 | Global speed limiter | Token bucket shared by all workers | S | P0 |
| 9 | Categories & routing rules | Extension / MIME / domain / size rules | S | P0 |
| 10 | Cookie / Referer / UA forwarding | Capture from browser, store per job | S | P0 |
| 11 | Browser extension + native host | Interception, bypass modifier, context menu | M | P0 |
| 12 | Queues & scheduler | Time windows, concurrency, completion actions | M | P1 |
| 13 | Per-job and per-queue speed limits, time-window profiles | Hierarchical limiter | S | P1 |
| 14 | Expired-link refresh | Update URL while preserving segments | S | P1 |
| 15 | Hash verification & AV hand-off | Post-processing pipeline | S | P1 |
| 16 | Mark-of-the-Web / quarantine attribute | Security metadata on completed files | S | P1 |
| 17 | Proxy & auth (Basic/Digest/NTLM/Kerberos) | Per-profile network settings | M | P1 |
| 18 | HLS download + remux | Manifest parse, AES-128, ffmpeg | L | P1 |
| 19 | DASH download + mux | MPD parse, audio/video mux | L | P2 |
| 20 | Site Grabber / spider | Crawl, filters, politeness, sync | L | P2 |
| 21 | FTP / FTPS / SFTP | Resume + segmentation | M | P2 |
| 22 | Adaptive connection count | Hill-climbing based on measured throughput | M | P1 |
| 23 | Mirror / Metalink multi-source | Same scheduler, multiple URLs | M | P2 |
| 24 | Clipboard URL monitor | Opt-in monitor with extension filters | S | P2 |
| 25 | Batch import/export | Text/CSV/JSON lists, transfer-list export | S | P1 |
| 26 | Duplicate detection & conflict dialog | By URL, by destination path, by size+name | S | P1 |
| 27 | Disk-space and path preflight | `shutil.disk_usage`, long-path and permission checks | S | P0 |
| 28 | Notifications & sounds | OS-native toast, completion sound | S | P2 |
| 29 | Localization (i18n) | Gettext/Fluent catalogs, RTL support | M | P2 |
| 30 | Auto-update & telemetry (opt-in) | Signed updates, crash reports | M | P2 |
| 31 | Download history & search | Persistent log of completed/failed items | S | P1 |
| 32 | Segment-map visualization | Live per-segment progress canvas | S | P2 |
| 33 | Command-line interface | `add`, `list`, `pause`, `resume`, `rm`, `watch` | S | P1 |
| 34 | Remote control (LAN / web UI) | Authenticated API for headless servers | M | P2 |
| 35 | Link-health check (batch HEAD) | Validate a list before queuing | S | P2 |

### 2.3 Detailed Configuration Categories & Settings

| Settings Area | Key Configurable Parameters & Options | Purpose & Behavior |
| :--- | :--- | :--- |
| **General** | Browser integration toggles per browser; monitored file extensions list; bypass hotkey/key; default save directory; download panel appearance/position; startup behavior | Controls how downloads are intercepted, where files land by default, and how UI prompts appear |
| **Connection** | Connection speed preset; max connections per download (e.g., 1-32); max retry attempts; retry delay/backoff; connection & read timeouts; global / per-download speed limit | Tunes concurrency, resilience against transient network failures, and bandwidth usage |
| **Downloads / File Types** | File extensions assigned to IDM vs. browser; automatic category rules; custom category names & folders; temporary directory location; post-download actions (AV scan, open file, run script) | Separates media/archives/installers from HTML/small assets and organizes output directories |
| **Queues & Scheduler** | Queue definitions; max concurrent downloads per queue; scheduled start/end timestamps; repeat/sync interval; post-queue action (None, Sleep, Hibernate, Shutdown, Disconnect) | Automates large/off-peak transfers and unattended system power-down |
| **Proxy & Dial-Up** | Proxy enable/disable; protocol/host/port; proxy username/password; bypass list (localhost/intranet); dial-up/network connection & hang-up rules | Routes traffic through corporate/privacy proxies and manages network connections |
| **Site Grabber** | Max crawl depth; same-host / subdomain / external link rules; file extension & size filters; concurrent spider connections; HTML/CSS/media parsing rules | Controls scope, politeness, and file selection during recursive site downloads |
| **Advanced** | User-Agent string; redirect handling; cookie/header forwarding rules; hash/integrity checks; logging/debug verbosity; custom protocols/ports | Fine-tunes edge-case HTTP behavior, compatibility, and diagnostics |

### 2.4 Settings Dictionary with Suggested Defaults

Use this as the schema for your configuration file and settings UI (a TOML rendering is in Appendix B).

| Key | Type | Suggested default | Range / notes |
| :--- | :--- | :--- | :--- |
| `general.default_save_dir` | path | OS Downloads folder | Must be writable; validate on save |
| `general.temp_dir` | path | `<save_dir>/.mydm-part` or OS temp | Prefer same volume as destination so the final rename is atomic and instant |
| `general.monitored_extensions` | list[str] | archives, installers, media, docs | Case-insensitive, no dots |
| `general.min_intercept_size` | bytes | 256 KiB | Ignore tiny files unless user-triggered |
| `general.bypass_modifier` | enum | `Alt` | Also context-menu "Download with browser" |
| `connection.max_connections` | int | 8 | 1-32 (warn above 16) |
| `connection.max_connections_per_host` | int | 8 | Hard cap across all jobs |
| `connection.min_split_bytes` | bytes | 4 MiB | Lower = more splits, more overhead |
| `connection.connect_timeout` | s | 15 | |
| `connection.read_timeout` | s | 45 | Stall detector |
| `connection.max_retries` | int | 8 | Per segment |
| `connection.backoff_base` | s | 1.0 | Exponential, capped at `backoff_max` |
| `connection.backoff_max` | s | 60 | |
| `connection.http2` | bool | false | Keep false for bulk segments |
| `connection.adaptive` | bool | true | Hill-climb connection count |
| `limits.global_bps` | bytes/s | 0 (unlimited) | |
| `limits.profiles[]` | list | none | `{days, start, end, bps}` windows |
| `limits.quota[]` | list | none | `{period, bytes, action: pause\|throttle}` |
| `queues[].name` | str | `Main` | |
| `queues[].max_concurrent` | int | 3 | |
| `queues[].schedule` | cron-like / windows | none | |
| `queues[].on_complete` | enum | `none` | `none, sleep, hibernate, shutdown, disconnect, command` |
| `network.proxy.mode` | enum | `system` | `none, system, manual, pac` |
| `network.proxy.url` | str | | `http://`, `https://`, `socks5://` |
| `network.proxy.bypass` | list | `localhost,127.0.0.1,::1` | |
| `network.user_agent` | str | product UA | Allow per-host override |
| `network.verify_tls` | bool | true | Never default to false |
| `network.ca_bundle` | path | system | For enterprise MITM CAs |
| `files.on_conflict` | enum | `rename` | `rename, overwrite, skip, ask` |
| `files.preallocate` | enum | `sparse` | `none, sparse, full` |
| `files.mark_of_the_web` | bool | true | |
| `post.verify_hash` | bool | true when hash provided | |
| `post.av_command` | str | empty | Placeholders: `{path}` |
| `post.open_when_done` | bool | false | |
| `logging.level` | enum | `INFO` | `DEBUG` may include URLs; never log secrets |
| `logging.redact_secrets` | bool | true | Cookies, tokens, `Authorization`, signed query params |
| `api.bind` | str | `127.0.0.1` | Never `0.0.0.0` unless remote control is explicitly enabled |
| `api.port` | int | random free port | Written to a user-only state file |
| `ui.theme` | enum | `system` | |
| `ui.language` | str | `auto` | |

---

## 3. How Servers Send Filenames & How Naming Resolution Works

Dynamic endpoints (such as `/download?file_id=8841` or `/export/csv`) often obscure the real filename in the request URL. A reliable download manager resolves the final filename through a strict **precedence pipeline**, followed by **sanitization** and **collision resolution**.

### 3.1 Where Filenames Come From (In Priority Order)

1. **`Content-Disposition` Header - Extended Parameter (`filename*`):**
   * Defined by RFC 5987 / RFC 8187: `Content-Disposition: attachment; filename="fallback.zip"; filename*=UTF-8''%E6%97%A5%E6%9C%AC%E8%AA%9E%20archive.zip`
   * Format is `<charset>'<language>'<percent-encoded-octets>`. Decoding with the specified charset (typically `UTF-8`) preserves international characters and spaces accurately.
   * RFC 8187 requires support for `UTF-8` and permits `ISO-8859-1`; treat any other charset label as unsupported and fall through.
2. **`Content-Disposition` Header - Standard Parameter (`filename`):**
   * Example: `Content-Disposition: attachment; filename="Annual_Report_2026.pdf"` or `inline; filename=data.csv`.
   * May be double-quoted (supporting backslash escapes like `\"` and `\\`) or unquoted token text. Often encoded as ISO-8859-1 / Latin-1 or UTF-8 depending on the server.
3. **Final Redirected URL Path (Post-Redirect):**
   * If `https://example.com/get?id=12` returns `302 Found` to `https://cdn.example.com/builds/tool-v4.2.0.dmg?sig=abc&exp=123`, strip the query string (`?...`) and fragment (`#...`), percent-decode the path safely, and extract the final path segment (`tool-v4.2.0.dmg`).
4. **Original Request URL Path:**
   * Used when there is no `Content-Disposition` header and no redirect to a more descriptive path.
5. **Stream / Playlist / Page Metadata:**
   * For HLS/DASH or media captures, titles or stream names may come from playlist metadata, HTML `<title>` / media attributes, or fallback naming rules.
6. **Fallback Base Name + `Content-Type` Extension Inference:**
   * If the path is empty or ends with `/` (e.g., `https://api.example.com/report/download`), use a fallback stem (e.g., `download` or `file`) and append an extension inferred from `Content-Type` (strip parameters like `; charset=utf-8`), such as:
     * `application/pdf` → `.pdf`
     * `application/zip` → `.zip`
     * `application/json` → `.json`
     * `text/csv` → `.csv`
     * `image/jpeg` → `.jpg`
     * `video/mp4` → `.mp4`
     * `application/octet-stream` → no assumed extension (or `.bin` if desired)

**Additional naming inputs worth supporting**

* **A browser-provided suggested name.** When the extension intercepts a download, the browser has already resolved a name using its own logic (`DownloadItem.filename`). Treat it as a high-priority hint, often *above* the URL-path fallback and *below* an explicit `Content-Disposition` you read yourself.
* **User override in the "File Info" dialog.** Always wins.
* **Magic-byte sniffing.** When the name has no extension and `Content-Type` is `application/octet-stream` or `binary/octet-stream`, inspect the first bytes (see 3.5).
* **Title from page metadata** for media captures, sanitized and truncated.

### 3.2 Header Parsing Pitfalls (Real-World Variations)

| Server behavior | Example | Correct handling |
| :--- | :--- | :--- |
| Both `filename` and `filename*` present | `filename="a.zip"; filename*=UTF-8''%E2%82%AC.zip` | Prefer `filename*`; use `filename` only if decoding fails |
| Unquoted with spaces (invalid but common) | `filename=My File.pdf` | Be lenient: take text up to `;` and trim |
| Escaped quotes | `filename="a\"b.txt"` | Unescape `\"` and `\\` |
| Raw UTF-8 bytes in a plain `filename` | header bytes are UTF-8 but transported as Latin-1 | Re-decode: `value.encode("latin-1").decode("utf-8")` if valid (mojibake repair), else keep |
| Percent-encoding in plain `filename` | `filename="caf%C3%A9.pdf"` | Heuristic: if it contains valid `%XX` sequences that decode as UTF-8 and the literal form has no other special use, decode |
| RFC 2047 encoded words (non-standard here) | `filename="=?UTF-8?B?5pel5pys6KqeLnppcA==?="` | Decode with `email.header.decode_header` |
| RFC 2231 continuations | `filename*0="long"; filename*1="name.zip"` | Rare; reassemble in index order or ignore and fall through |
| Case variance | `FILENAME=`, `Filename*=` | Parameter names are case-insensitive |
| `inline` vs `attachment` | `inline; filename=report.pdf` | Still a filename; the disposition type only affects browser behavior |
| Multiple `Content-Disposition` headers | Duplicated by a proxy | Use the last well-formed one; log a warning |
| Name equals a directory | `filename=".."` or `filename="/"` | Reject and fall through |

### 3.3 Reference Implementation: Filename Resolver

This module is self-contained and has no third-party dependencies. It implements the full precedence pipeline from 3.1, the parsing rules from 3.2, and the sanitization and collision rules from 3.4.

```python
# mydm/filenames.py
from __future__ import annotations

import mimetypes
import os
import re
import unicodedata
from dataclasses import dataclass
from email.header import decode_header, make_header
from pathlib import PurePosixPath
from typing import Mapping, Optional
from urllib.parse import unquote, unquote_to_bytes, urlsplit

# ---------- 1. Content-Disposition parsing ----------

_TOKEN = r"[A-Za-z0-9!#$%&'*+.^_`|~-]+"
_PARAM_RE = re.compile(
    rf"""
    ;\s*
    (?P<name>{_TOKEN})\s*=\s*
    (?P<value>"(?:[^"\\]|\\.)*"|[^;]*)
    """,
    re.VERBOSE,
)
_EXT_VALUE_RE = re.compile(r"^(?P<charset>[^']*)'(?P<lang>[^']*)'(?P<data>.*)$", re.DOTALL)
_PCT_RE = re.compile(r"%[0-9A-Fa-f]{2}")
_ALLOWED_CHARSETS = {"utf-8", "utf8", "iso-8859-1", "latin-1", "latin1"}


def _unquote_quoted_string(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
        value = re.sub(r"\\(.)", r"\1", value)  # unescape \" and \\
    return value


def _decode_ext_value(value: str) -> Optional[str]:
    """Decode RFC 8187 ext-value: charset'lang'percent-encoded-octets."""
    m = _EXT_VALUE_RE.match(value.strip().strip('"'))
    if not m:
        return None
    charset = (m["charset"] or "utf-8").lower()
    if charset not in _ALLOWED_CHARSETS:
        return None
    try:
        return unquote_to_bytes(m["data"]).decode(charset)
    except (UnicodeDecodeError, LookupError):
        return None


def _repair_plain_filename(value: str) -> str:
    # 1) RFC 2047 encoded words, e.g. =?UTF-8?B?...?=
    if "=?" in value and "?=" in value:
        try:
            value = str(make_header(decode_header(value)))
        except Exception:
            pass
    # 2) Mojibake: UTF-8 bytes that were decoded as Latin-1 by an HTTP library
    if any(ord(ch) > 127 for ch in value):
        try:
            value = value.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    # 3) Percent-encoding inside a plain filename (non-standard but common)
    if _PCT_RE.search(value):
        try:
            decoded = unquote_to_bytes(value).decode("utf-8")
            value = decoded
        except UnicodeDecodeError:
            pass
    return value


def parse_content_disposition(header_value: str | None) -> Optional[str]:
    """Return the best filename candidate or None."""
    if not header_value:
        return None
    params: dict[str, str] = {}
    for m in _PARAM_RE.finditer(";" + header_value if not header_value.lstrip().startswith(";") else header_value):
        name = m["name"].lower()
        params[name] = m["value"]

    # Priority 1: filename*  (RFC 8187)
    if "filename*" in params:
        decoded = _decode_ext_value(params["filename*"])
        if decoded:
            return decoded
    # Priority 2: filename
    if "filename" in params:
        raw = _unquote_quoted_string(params["filename"])
        if raw:
            return _repair_plain_filename(raw)
    return None


# ---------- 2. URL-derived names ----------

def name_from_url(url: str) -> Optional[str]:
    path = urlsplit(url).path  # drops ?query and #fragment
    if not path or path.endswith("/"):
        return None
    # unquote AFTER splitting so %2F inside a segment cannot create a path
    segment = PurePosixPath(path).name
    segment = unquote(segment)
    return segment or None


# ---------- 3. Content-Type to extension ----------

_EXT_OVERRIDES = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/gzip": ".gz",
    "application/x-gzip": ".gz",
    "application/x-tar": ".tar",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
    "application/vnd.rar": ".rar",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "text/html": ".html",
    "image/jpeg": ".jpg",   # mimetypes may return .jpe on some platforms
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/x-wav": ".wav",
    "application/vnd.apple.mpegurl": ".m3u8",
    "application/x-mpegurl": ".m3u8",
    "application/dash+xml": ".mpd",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/x-msdownload": ".exe",
    "application/vnd.microsoft.portable-executable": ".exe",
    "application/x-apple-diskimage": ".dmg",
    "application/vnd.android.package-archive": ".apk",
}
_NO_INFO_TYPES = {"application/octet-stream", "binary/octet-stream", "application/force-download",
                  "application/download", "application/x-download"}


def ext_from_content_type(content_type: str | None) -> Optional[str]:
    if not content_type:
        return None
    mime = content_type.split(";")[0].strip().lower()
    if mime in _NO_INFO_TYPES:
        return None
    return _EXT_OVERRIDES.get(mime) or mimetypes.guess_extension(mime)


# ---------- 4. Magic-byte sniffing (used only when everything else is uninformative) ----------

_MAGIC = [
    (b"%PDF-", ".pdf"),
    (b"PK\x03\x04", ".zip"),
    (b"\x1f\x8b", ".gz"),
    (b"7z\xbc\xaf\x27\x1c", ".7z"),
    (b"Rar!\x1a\x07", ".rar"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"MZ", ".exe"),
    (b"\x7fELF", ""),
    (b"#EXTM3U", ".m3u8"),
    (b"ID3", ".mp3"),
    (b"OggS", ".ogg"),
    (b"fLaC", ".flac"),
]


def sniff_extension(first_bytes: bytes) -> Optional[str]:
    for sig, ext in _MAGIC:
        if first_bytes.startswith(sig):
            return ext or None
    if len(first_bytes) >= 12 and first_bytes[4:8] == b"ftyp":
        return ".mp4"
    if first_bytes[:4] == b"RIFF" and first_bytes[8:12] == b"WAVE":
        return ".wav"
    return None


# ---------- 5. Sanitization ----------

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL",
                 *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_COMPOUND_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tar.lz", ".tar.lzma", ".user.js")
MAX_NAME_BYTES = 200  # leave headroom under the 255-byte limit common to ext4/NTFS/APFS


def split_name(name: str) -> tuple[str, str]:
    lower = name.lower()
    for suf in _COMPOUND_SUFFIXES:
        if lower.endswith(suf) and len(name) > len(suf):
            return name[: -len(suf)], name[-len(suf):]
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:          # no dot, or dotfile like ".bashrc"
        return name, ""
    return stem, "." + ext


def sanitize_filename(name: str, *, fallback: str = "download", replacement: str = "_") -> str:
    # Directory components: split on BOTH separators, keep only the last segment
    name = name.replace("\\", "/").split("/")[-1]
    name = unicodedata.normalize("NFC", name)
    name = _ILLEGAL.sub(replacement, name)
    name = name.strip(" \t\r\n")          # leading/trailing whitespace
    name = name.rstrip(". ")              # Windows forbids trailing dots and spaces
    name = name.lstrip()
    if name in {"", ".", ".."}:
        name = fallback
    stem, ext = split_name(name)
    if stem.split(".")[0].upper() in _WIN_RESERVED:   # CON, CON.txt, nul.tar.gz ...
        stem = replacement + stem
    # Enforce a byte-length cap while preserving the extension
    budget = MAX_NAME_BYTES - len(ext.encode("utf-8"))
    encoded = stem.encode("utf-8")
    if len(encoded) > max(budget, 1):
        stem = encoded[: max(budget, 1)].decode("utf-8", errors="ignore").rstrip(". ")
    return (stem or fallback) + ext


# ---------- 6. Collision resolution ----------

def unique_path(directory: str, filename: str, *, reserved: set[str] | None = None) -> str:
    """Return a path that does not exist (case-insensitively on Windows/macOS)."""
    reserved = reserved or set()
    stem, ext = split_name(filename)
    candidate = filename
    n = 0
    while True:
        full = os.path.join(directory, candidate)
        if candidate.lower() not in {r.lower() for r in reserved} and not os.path.exists(full):
            return full
        n += 1
        candidate = f"{stem} ({n}){ext}"


# ---------- 7. The full pipeline ----------

@dataclass
class ResolvedName:
    filename: str
    source: str   # content-disposition | browser | final-url | request-url | content-type | fallback


def resolve_filename(
    *,
    headers: Mapping[str, str],
    request_url: str,
    final_url: str | None = None,
    browser_hint: str | None = None,
    first_bytes: bytes | None = None,
    user_override: str | None = None,
    fallback_stem: str = "download",
) -> ResolvedName:
    ctype = headers.get("content-type")

    if user_override:
        return ResolvedName(sanitize_filename(user_override), "user")

    candidate, source = None, ""
    for src, getter in (
        ("content-disposition", lambda: parse_content_disposition(headers.get("content-disposition"))),
        ("browser",             lambda: browser_hint),
        ("final-url",           lambda: name_from_url(final_url) if final_url else None),
        ("request-url",         lambda: name_from_url(request_url)),
    ):
        value = getter()
        if value:
            candidate, source = value, src
            break

    if candidate is None:
        candidate, source = fallback_stem, "fallback"

    name = sanitize_filename(candidate, fallback=fallback_stem)

    # Add an extension if there is none, using Content-Type, then magic bytes
    _, ext = split_name(name)
    if not ext:
        guessed = ext_from_content_type(ctype) or (sniff_extension(first_bytes) if first_bytes else None)
        if guessed:
            name += guessed
            if source == "fallback":
                source = "content-type"
    return ResolvedName(name, source)
```

### 3.4 Sanitization & Collision Handling
Once a candidate filename is extracted:

* **Strip Path Traversal & Directory Components:** Extract only the base filename after splitting on both `/` and `\`. Reject or strip `.` and `..` so a header like `../../Windows/System32/evil.exe` can never escape the destination folder.
* **Sanitize Illegal & Control Characters:** Remove or replace characters forbidden by filesystems (especially Windows NTFS: `<`, `>`, `:`, `"`, `/`, `\`, `|`, `?`, `*`), ASCII control characters (`0x00-0x1F`, `0x7F`), and leading/trailing spaces or trailing dots (`.`). Also guard against reserved Windows device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, including with extensions like `CON.txt`).
* **Handle Missing or Double/Odd Extensions:** If a server sends `filename="archive"` with `Content-Type: application/gzip`, appending `.gz` when no extension is present helps the OS and category router identify the file.
* **Resolve Duplicate Filenames:**
  * If a destination file already exists and is **not** an active/resumable part of the current job, generate a unique name by inserting a counter before the extension: `report.pdf` → `report (1).pdf` → `report (2).pdf` (for multi-part extensions like `.tar.gz`, split cleanly before `.tar.gz` so it becomes `archive (1).tar.gz`).

**Additional hardening rules**

* **Unicode normalization:** normalize to NFC so visually identical names do not produce duplicates (macOS filesystems may store NFD).
* **Length limits:** most filesystems cap a *component* at 255 **bytes** (not characters). Non-ASCII names hit this sooner. Truncate by bytes and keep the extension. On Windows also watch total path length (`MAX_PATH` = 260 unless long paths are enabled; use the `\\?\` prefix for paths you control).
* **Alternate Data Streams (Windows):** a `:` in a name (`file.txt:evil.exe`) addresses an NTFS stream. The sanitizer replaces `:`; do not remove that rule.
* **Bidirectional-text tricks:** strip Unicode bidi override characters (`U+202A-U+202E`, `U+2066-U+2069`) which can disguise `exe` as `fdp.`-style names in file lists.
* **Dangerous extension policy:** optionally flag executables/scripts (`.exe`, `.msi`, `.bat`, `.cmd`, `.ps1`, `.js`, `.vbs`, `.scr`, `.lnk`) from untrusted hosts with a warning, and never auto-open them.
* **Case-insensitive collisions:** on Windows/macOS compare lowercased names when checking for duplicates, including names reserved by *other in-flight jobs* writing to the same folder.
* **Atomic reservation:** reserve the final filename in the database (`UNIQUE(dest_dir, filename)` among active jobs) at job creation to avoid two simultaneous jobs choosing the same `report (1).pdf`.

### 3.5 Test Table for the Resolver

Use these as parametrized unit tests (Section 6):

| Input headers / URL | Expected filename |
| :--- | :--- |
| `CD: attachment; filename="Annual_Report_2026.pdf"` | `Annual_Report_2026.pdf` |
| `CD: attachment; filename="fallback.zip"; filename*=UTF-8''%E6%97%A5%E6%9C%AC%E8%AA%9E%20archive.zip` | `日本語 archive.zip` |
| `CD: inline; filename=data.csv` | `data.csv` |
| `CD: attachment; filename="../../Windows/System32/evil.exe"` | `evil.exe` |
| `CD: attachment; filename="CON.txt"` | `_CON.txt` |
| `CD: attachment; filename="a\"b.txt"` | `a_b.txt` |
| no CD; final URL `https://cdn.x.com/builds/tool-v4.2.0.dmg?sig=abc` | `tool-v4.2.0.dmg` |
| no CD; URL `https://api.x.com/report/download`; `Content-Type: application/pdf` | `download.pdf` |
| no CD; URL `https://x.com/dl/`; `Content-Type: application/octet-stream`; body begins `PK\x03\x04` | `download.zip` |
| `CD: attachment; filename="archive"; Content-Type: application/gzip` | `archive.gz` |
| existing `archive.tar.gz` | `archive (1).tar.gz` |
| `CD: attachment; filename="trailing.dots..."` | `trailing.dots` |
| name of 400 ASCII characters + `.pdf` | truncated stem, extension kept, total bytes ≤ 200 |

---

## 4. Blueprint: Building an Alternative with a Python Download Engine

Using **Python** for the download engine gives you rapid development, rich networking/async/threading libraries, clean SQLite integration, and easy subprocess orchestration (e.g., `ffmpeg` for media streams).

**Design goals** (use these to arbitrate trade-offs):

1. **Never corrupt or silently truncate a file.** Correctness beats speed.
2. **Always resumable.** Any crash, kill, or power loss costs at most a few seconds of progress.
3. **Polite and adaptive.** Use as many connections as help, no more.
4. **Secure by default.** Secrets are redacted, local APIs are authenticated, filenames are sanitized.
5. **Observable.** Every state change and failure has a structured reason a UI can display.
6. **Layered.** Engine library → local API → UIs/CLI/extension. The engine must be usable with no UI.

### 4.1 Recommended Python Tech Stack

* **HTTP & Async/Concurrent Networking:** `httpx` (supports HTTP/1.1, HTTP/2, timeouts, proxies, streaming) or `aiohttp` / `requests` + `urllib3` pool managers. Using `httpx` (async or threaded workers) or `requests.Session` per worker thread with `urllib3` connection pooling is straightforward and rock-solid.
* **Concurrency Model:**
  * **ThreadPool / Asyncio Tasks for I/O:** Network reads and disk writes are I/O-bound, making `asyncio` or a `ThreadPoolExecutor` ideal. A hybrid `asyncio` coordinator + bounded worker pool (or dedicated worker threads per active segment) gives fine-grained control over pause/resume, dynamic chunk splitting, and token-bucket rate limiting.
* **Persistence:** Built-in `sqlite3` (with WAL mode enabled for concurrent reads from UI/CLI and writes from the engine) plus `.part` files or pre-allocated target files.
* **CLI / Daemon / API:** `typer` or `argparse` for CLI, `fastapi` + `uvicorn` (bound strictly to `127.0.0.1` with a session/auth token) for local IPC with a desktop UI (Tauri, Electron, PySide6/PyQt, or Textual) and the browser Native Messaging host.
* **Media Streams (Optional):** `m3u8` / `pycryptodome` / `ffmpeg` subprocesses for HLS/DASH playlist parsing, decryption, and muxing.

**Library choices with rationale**

| Concern | Primary choice | Alternatives | Why / trade-off |
| :--- | :--- | :--- | :--- |
| Python version | **3.11+** | 3.10 | `asyncio.TaskGroup`, `ExceptionGroup`, faster interpreter, better `tomllib` |
| HTTP client | `httpx` (HTTP/1.1 for segments) | `aiohttp`, `requests`+threads, `pycurl` | `httpx` has clean streaming, proxies, DigestAuth; `aiohttp` is often a bit faster; `pycurl` is fastest and has FTP/SFTP but a rougher API |
| Event loop | `asyncio` (+ `uvloop` on Linux/macOS) | threads | A single event loop makes the segment map race-free without locks (no `await` inside map mutations) |
| Disk I/O | `asyncio.to_thread` with per-worker file handles | `aiofiles`, a dedicated writer thread | Per-worker handles avoid contention; `os.pwrite` is POSIX-only, so use `seek`+`write` on a private handle to stay portable |
| DB | `sqlite3` (WAL) | `aiosqlite`, SQLAlchemy | Keep DB calls in `to_thread`; batch writes in a transaction |
| API | `fastapi` + `uvicorn` | `aiohttp.web`, `starlette` | Typed models, OpenAPI docs, WebSocket for live events |
| CLI | `typer` | `click`, `argparse` | Subcommands with little code |
| HTML parsing (spider) | `selectolax` or `lxml` | `beautifulsoup4` | Speed; `bs4` is friendlier but slower |
| Playlist parsing | `m3u8` package or a small custom parser | | HLS parsing is simple enough to own |
| Crypto (AES-128 HLS) | `cryptography` | `pycryptodome` | AES-CBC with PKCS7 padding handling |
| Packaging | PyInstaller / Nuitka | `briefcase`, `shiv` | Native-host needs a standalone executable on Windows |
| Desktop UI | PySide6 (Qt) | Tauri + web UI, Electron, Textual | Qt is native and Python-first; web UIs pair well with the local API |
| Logging | `structlog` or stdlib `logging` with JSON formatter | | Add a redaction filter |
| Testing | `pytest`, `pytest-asyncio`, `hypothesis` | | Section 6 |

### 4.2 System Architecture

```text
+-------------------------------------------------------------------+
| Browser Extension (Chrome/Edge/Firefox)                          |
|  - Intercepts downloads & media streams                           |
|  - Captures URL, Cookies, Referer, User-Agent                     |
+---------------------------------+---------------------------------+
                                  | Native Messaging (JSON over stdin/stdout)
                                  v
+-------------------------------------------------------------------+
| Desktop UI / CLI / Local Control API (FastAPI on 127.0.0.1)       |
|  - Add/pause/resume/cancel jobs, manage queues & categories       |
|  - Streams live progress, speeds, and segment states to UI        |
+---------------------------------+---------------------------------+
                                  | Internal Engine Commands & Events
                                  v
+-------------------------------------------------------------------+
| Python Download Engine                                            |
|  +-----------------------+  +----------------------------------+  |
|  | Queue & Scheduler     |  | Dynamic Segment Coordinator      |  |
|  | - Concurrency limits  |  | - Capability probe (HEAD/Range)  |  |
|  | - Speed limiter       |  | - Midpoint chunk splitting       |  |
|  | - Time windows/hooks  |  | - Retry & 206/200 validation     |  |
|  +-----------+-----------+  +----------------+-----------------+  |
|              |                               |                    |
|              v                               v                    |
|  +-----------------------+  +----------------------------------+  |
|  | Filename Resolver &   |  | Storage & State Manager          |  |
|  | Category Router       |  | - SQLite (WAL) job/chunk state   |  |
|  | - RFC 5987/8187       |  | - Offset writes & atomic rename  |  |
|  | - Sanitizer & dedup   |  | - Hash & AV post-processing      |  |
|  +-----------------------+  +----------------------------------+  |
+-------------------------------------------------------------------+
```

**Process model options**

| Option | Description | Pros | Cons |
| :--- | :--- | :--- | :--- |
| **A. Single process** | UI + engine in one Python process | Simplest | UI freezes if the engine blocks; crash takes both down |
| **B. Daemon + clients (recommended)** | Engine runs as a background service/tray app; UI, CLI, and native host are thin clients over the local API | Survives UI close; scriptable; headless use; browser can add jobs when UI is closed | Needs a local IPC contract, a lockfile, and a start-on-demand mechanism |
| **C. Engine as library only** | Embed in other apps | Maximum reuse | No shared state across apps |

Option B implementation notes:

* **Single-instance lock:** an OS file lock (`msvcrt.locking` / `fcntl.flock`) on `~/.mydm/engine.lock`.
* **Discovery file:** `~/.mydm/api.json` with `{"port": 51423, "token": "<random 256-bit>", "pid": 1234}`, created with mode `0600` (user-only ACL on Windows).
* **Start-on-demand:** the native host or CLI starts the engine if the discovery file is missing or the PID is dead.

**Data flow for a browser-intercepted download**

```text
1. Extension: downloads.onCreated(item) -> cancel browser download -> gather cookies/referrer/UA
2. Extension -> Native host (stdin JSON: {"type":"add","url":...,"headers":{...},"cookies":[...],"filename_hint":...})
3. Native host -> Engine API: POST /v1/downloads (Bearer token from api.json)
4. Engine: create job (status=queued) -> admission by queue -> status=probing
5. Probe -> filename resolution -> preflight (disk space, path) -> segment plan -> status=downloading
6. Workers stream bytes -> offset writes -> checkpoints (every 1-5 s) -> events over WebSocket
7. Finalize: verify -> hash/AV -> atomic rename -> category routing -> status=completed
8. Engine -> Native host -> Extension: notification ("Completed: name.ext")
```

### 4.3 Suggested Project Layout

```text
mydm/
├── pyproject.toml
├── src/mydm/
│   ├── __init__.py
│   ├── config.py            # typed settings (pydantic or dataclasses), TOML load/save
│   ├── errors.py            # exception taxonomy (retryable vs fatal vs needs-user)
│   ├── models.py            # Job, Segment rows, enums, event payloads
│   ├── db.py                # schema, migrations (PRAGMA user_version), repositories
│   ├── http_client.py       # client factory, cookie import, proxy, redirect policy
│   ├── probe.py             # capability probe, Content-Range parsing
│   ├── filenames.py         # resolver, sanitizer, collision (Section 3.3)
│   ├── categories.py        # rule engine for destination routing
│   ├── segments.py          # SegmentMap: create/restore/acquire/claim/commit/invariants
│   ├── ratelimit.py         # TokenBucket + hierarchical limiter + time-window profiles
│   ├── writer.py            # preallocation, offset writes, fsync
│   ├── worker.py            # segment worker: request, validate, stream, retry
│   ├── runner.py            # DownloadRunner: prepare -> transfer -> finalize
│   ├── adaptive.py          # connection-count controller
│   ├── engine.py            # Engine: job registry, admission, pause/resume, events
│   ├── queues.py            # queue admission + scheduler + power actions
│   ├── postprocess.py       # hash, AV, mark-of-the-web, open/run actions
│   ├── api.py               # FastAPI app + WebSocket events + auth
│   ├── cli.py               # typer commands
│   ├── media/
│   │   ├── hls.py
│   │   └── dash.py
│   ├── grabber.py           # site spider
│   ├── ftp.py               # optional FTP/SFTP backends
│   └── native_host/host.py  # native messaging stdio bridge
├── extension/
│   ├── manifest.json
│   ├── background.js
│   └── popup/…
├── tests/
│   ├── fixtures/server.py   # range-capable, throttled, fault-injecting test server
│   └── …
└── packaging/               # PyInstaller specs, installers, native-host manifests
```

### 4.4 Core Data Model

#### 4.4.1 SQLite Schema (Base Tables)

```sql
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    effective_url TEXT,
    filename TEXT NOT NULL,
    dest_dir TEXT NOT NULL,
    temp_path TEXT NOT NULL,
    category TEXT DEFAULT 'General',
    queue_name TEXT DEFAULT 'Default',
    status TEXT NOT NULL, -- queued, probing, downloading, paused, completed, failed, cancelled
    total_size INTEGER, -- NULL if unknown
    supports_ranges INTEGER DEFAULT 0,
    etag TEXT,
    last_modified TEXT,
    headers_json TEXT, -- Cookie, Referer, User-Agent, custom auth
    max_connections INTEGER DEFAULT 8,
    bytes_downloaded INTEGER DEFAULT 0,
    error_message TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    download_id TEXT NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
    start_byte INTEGER NOT NULL,
    end_byte INTEGER NOT NULL, -- inclusive
    current_byte INTEGER NOT NULL,
    status TEXT NOT NULL, -- pending, active, completed, failed
    worker_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_segments_download ON segments(download_id, status);
CREATE INDEX IF NOT EXISTS idx_downloads_queue_status ON downloads(queue_name, status);
```

#### 4.4.2 Recommended Extended Schema (Production)

The base tables are enough for a prototype. A real product needs the additional columns and tables below. Apply them as numbered migrations tracked with `PRAGMA user_version`.

```sql
-- Additional columns on downloads (migration 2)
ALTER TABLE downloads ADD COLUMN orig_url_sha256 TEXT;          -- duplicate detection without storing secrets twice
ALTER TABLE downloads ADD COLUMN content_type TEXT;
ALTER TABLE downloads ADD COLUMN etag_is_weak INTEGER DEFAULT 0;
ALTER TABLE downloads ADD COLUMN priority INTEGER DEFAULT 0;     -- higher starts first
ALTER TABLE downloads ADD COLUMN speed_limit_bps INTEGER;        -- per-job cap, NULL = inherit
ALTER TABLE downloads ADD COLUMN expected_hash TEXT;             -- "sha256:abcd..."
ALTER TABLE downloads ADD COLUMN hash_result TEXT;               -- computed digest
ALTER TABLE downloads ADD COLUMN referrer TEXT;
ALTER TABLE downloads ADD COLUMN page_title TEXT;
ALTER TABLE downloads ADD COLUMN kind TEXT DEFAULT 'http';       -- http | hls | dash | ftp | sftp
ALTER TABLE downloads ADD COLUMN started_at REAL;
ALTER TABLE downloads ADD COLUMN completed_at REAL;
ALTER TABLE downloads ADD COLUMN error_code TEXT;                -- machine-readable: NEEDS_REFRESH, FILE_CHANGED, ...
ALTER TABLE downloads ADD COLUMN retry_count INTEGER DEFAULT 0;
ALTER TABLE downloads ADD COLUMN generation INTEGER DEFAULT 0;   -- optimistic-concurrency counter

-- Secrets are stored separately so they can be encrypted/omitted from exports
CREATE TABLE IF NOT EXISTS job_secrets (
    download_id TEXT PRIMARY KEY REFERENCES downloads(id) ON DELETE CASCADE,
    cookies_json TEXT,         -- [{name,value,domain,path,secure,expires}]
    auth_json TEXT,            -- {"scheme":"basic","username":...,"password":...}
    extra_headers_json TEXT
);

CREATE TABLE IF NOT EXISTS queues (
    name TEXT PRIMARY KEY,
    max_concurrent INTEGER NOT NULL DEFAULT 3,
    speed_limit_bps INTEGER,
    schedule_json TEXT,        -- windows / recurrence
    on_complete TEXT DEFAULT 'none',
    enabled INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS categories (
    name TEXT PRIMARY KEY,
    directory TEXT NOT NULL,
    rules_json TEXT NOT NULL   -- ordered list of match rules
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quota_usage (
    period_key TEXT PRIMARY KEY,   -- e.g. "day:2026-11-19" / "month:2026-11"
    bytes INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (   -- optional audit/history log
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    download_id TEXT,
    ts REAL NOT NULL,
    level TEXT NOT NULL,
    code TEXT,
    message TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_dest
    ON downloads(dest_dir, filename)
    WHERE status IN ('queued','probing','downloading','paused');
CREATE INDEX IF NOT EXISTS idx_downloads_urlhash ON downloads(orig_url_sha256);
```

Operational notes:

* **WAL + `synchronous=NORMAL`** is a good default: durable across application crashes; a power loss can lose the last few transactions, which is acceptable because the *file data* fsync ordering (1.4.2) keeps the watermark conservative anyway.
* **Batch segment updates** in one transaction per checkpoint (`executemany`), not one commit per segment.
* **Run DB calls off the event loop** via `asyncio.to_thread`, or use a dedicated DB thread with a queue.
* **Never store plaintext credentials in `downloads.headers_json`.** Keep them in `job_secrets` and consider OS keyring encryption (`keyring` package) for passwords.

#### 4.4.3 Job State Machine

```text
                +----------+  admit   +---------+  probe ok   +-------------+
  add --------> | queued   | -------> | probing | ----------> | downloading |
                +----+-----+          +----+----+             +------+------+
                     ^                     | fatal                   |  ^
                     |                     v                         |  | resume
        schedule     |                +--------+     pause/stop      v  |
        window opens |                | failed | <------------+  +--------+
                     |                +---+----+   error      |  | paused |
                     |                    | retry              |  +--------+
                     +--------------------+                    |
                                                               | all segments done
   needs_refresh (403/410) <-- from probing/downloading        v
   file_changed (ETag/size)  <-- from probing/downloading   +-----------+     +-----------+
   (both resume to queued after the user supplies a fresh URL or confirms restart)   | finalizing| --> | completed |
                                                            +-----------+     +-----------+
   cancelled  <-- from any non-terminal state (deletes .part, keeps history)
```

| From | To | Trigger | Side effects |
| :--- | :--- | :--- | :--- |
| `queued` | `probing` | Queue admission | Start runner |
| `probing` | `downloading` | Probe OK, preflight OK | Create/restore segments |
| `probing` | `failed` | Fatal HTTP/auth/disk error | Record `error_code` |
| `downloading` | `paused` | User pause, network down, schedule window closed | Cancel workers, flush + checkpoint |
| `downloading` | `needs_refresh` | 403/410 after one re-resolve attempt | Keep segments; ask for new URL |
| `downloading` | `file_changed` | Validator mismatch | Keep partial until the user chooses restart/abort |
| `downloading` | `finalizing` | All segments `completed` | |
| `finalizing` | `completed` | Verify OK, rename OK | Hash/AV/MOTW/category routing, notify |
| any non-terminal | `cancelled` | User cancel | Delete `.part` (configurable) |
| `failed` / `needs_refresh` / `file_changed` | `queued` | User retry/refresh/restart | Reset as appropriate |

Treat `needs_refresh` and `file_changed` as first-class statuses (the base schema comment lists fewer). They drive distinct UI affordances.

### 4.5 Core Engine Reference Code

The code in this section is a compact but functional reference for the engine core. It targets Python 3.11+, `httpx`, and the standard library. It prioritizes clarity and correctness over completeness; Section 6 describes how to prove it correct.

#### 4.5.1 Error taxonomy (`errors.py`)

```python
# mydm/errors.py
from __future__ import annotations


class PydmError(Exception):
    code = "ERROR"


# ---- retryable: the worker backs off and tries again ----
class RetryableError(PydmError):
    code = "RETRYABLE"
    def __init__(self, msg: str = "", retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class RetryableHTTP(RetryableError):
    code = "HTTP_RETRYABLE"


class ShortBody(RetryableError):
    """Server ended the body before the requested range was complete."""
    code = "SHORT_BODY"


# ---- needs the user / the runner to decide ----
class NeedsRefresh(PydmError):
    code = "NEEDS_REFRESH"      # 403/410: link expired or forbidden


class FileChanged(PydmError):
    code = "FILE_CHANGED"       # validator or size mismatch


class AuthRequired(PydmError):
    code = "AUTH_REQUIRED"      # 401 / 407


# ---- fatal ----
class RangeIgnored(PydmError):
    code = "RANGE_IGNORED"      # 200 where 206 was required


class RangeNotSatisfiable(PydmError):
    code = "RANGE_416"


class FatalHTTP(PydmError):
    code = "HTTP_FATAL"


class InsufficientSpace(PydmError):
    code = "DISK_SPACE"


class ProtocolError(PydmError):
    code = "PROTOCOL"
```

#### 4.5.2 Segment map with dynamic midpoint splitting (`segments.py`)

All methods are synchronous and contain no `await`, so when every caller runs on the **same asyncio event loop** each method is atomic with respect to the others. No locks are needed. If you move workers to real threads, wrap every mutation in a `threading.Lock`.

```python
# mydm/segments.py
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Optional


class SegStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class Segment:
    id: int
    start: int                 # inclusive
    end: int                   # inclusive; shrinks when the segment is split
    pos: int                   # next byte to CLAIM (reserved for a worker to write)
    written: int               # next byte NOT yet written to disk (durability watermark)
    status: SegStatus = SegStatus.PENDING
    owner: Optional[str] = None

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    @property
    def unclaimed(self) -> int:
        return max(0, self.end - self.pos + 1)

    @property
    def remaining(self) -> int:
        return max(0, self.end + 1 - self.written)


class SegmentMap:
    def __init__(self, total: int, min_split: int):
        self.total = total
        self.min_split = max(1, min_split)
        self._segs: list[Segment] = []
        self._next_id = 1

    # ---------- construction ----------
    @classmethod
    def create(cls, total: int, initial: int, min_split: int) -> "SegmentMap":
        m = cls(total, min_split)
        n = max(1, min(initial, total // m.min_split))   # never smaller than min_split
        base, extra = divmod(total, n)
        start = 0
        for i in range(n):
            size = base + (1 if i < extra else 0)
            m._add(start, start + size - 1)
            start += size
        return m

    @classmethod
    def restore(cls, total: int, min_split: int, rows: Iterable[tuple]) -> "SegmentMap":
        """rows: (id, start, end, current_byte, status). 'active' becomes 'pending'.
        pos is reset to the durable watermark so interrupted bytes are re-fetched."""
        m = cls(total, min_split)
        for sid, start, end, current, status in rows:
            st = SegStatus(status)
            if st is SegStatus.ACTIVE or st is SegStatus.FAILED:
                st = SegStatus.PENDING
            seg = Segment(sid, start, end, pos=current, written=current, status=st)
            if seg.written > seg.end:
                seg.status = SegStatus.COMPLETED
            m._segs.append(seg)
            m._next_id = max(m._next_id, sid + 1)
        return m

    def _add(self, start: int, end: int, status: SegStatus = SegStatus.PENDING) -> Segment:
        seg = Segment(self._next_id, start, end, pos=start, written=start, status=status)
        self._next_id += 1
        self._segs.append(seg)
        return seg

    # ---------- scheduling ----------
    def acquire(self, owner: str) -> Optional[Segment]:
        """Give `owner` work: a pending segment, or half of the largest active one."""
        for s in self._segs:
            if s.status is SegStatus.PENDING:
                s.status, s.owner = SegStatus.ACTIVE, owner
                return s

        victim, best = None, 0
        for s in self._segs:
            if s.status is SegStatus.ACTIVE and s.unclaimed > best:
                victim, best = s, s.unclaimed
        if victim is None or best < 2 * self.min_split:
            return None

        mid = victim.pos + best // 2            # first byte of the stolen half
        stolen = self._add(mid, victim.end, SegStatus.ACTIVE)
        stolen.owner = owner
        victim.end = mid - 1                    # victim keeps [.., mid-1]
        return stolen

    def claim(self, seg: Segment, n: int) -> int:
        """Reserve up to n bytes at seg.pos. Returns how many the caller may write
        (0 means the tail of this segment now belongs to someone else)."""
        allowed = max(0, min(n, seg.end - seg.pos + 1))
        seg.pos += allowed
        return allowed

    def commit(self, seg: Segment, n: int) -> None:
        seg.written += n

    def complete(self, seg: Segment) -> None:
        seg.status, seg.owner = SegStatus.COMPLETED, None

    def release(self, seg: Segment) -> None:
        """Give a segment back (e.g. worker cancelled): resume from the watermark."""
        seg.pos = seg.written
        if seg.status is SegStatus.ACTIVE:
            seg.status, seg.owner = SegStatus.PENDING, None

    # ---------- introspection ----------
    @property
    def segments(self) -> list[Segment]:
        return self._segs

    @property
    def bytes_done(self) -> int:
        return sum(s.written - s.start for s in self._segs)

    @property
    def is_complete(self) -> bool:
        return all(s.status is SegStatus.COMPLETED for s in self._segs)

    def snapshot(self) -> list[tuple]:
        """Rows for the DB: (id, start, end, current_byte, status). Take BEFORE fsync."""
        return [(s.id, s.start, s.end, s.written, s.status.value) for s in self._segs]

    def check_invariants(self) -> None:
        segs = sorted(self._segs, key=lambda s: s.start)
        expect = 0
        for s in segs:
            assert s.start == expect, f"gap/overlap at {expect}: {s}"
            assert s.start <= s.written <= s.pos <= s.end + 1, f"bad cursors: {s}"
            expect = s.end + 1
        assert expect == self.total, f"coverage {expect} != total {self.total}"
```

Why `pos` and `written` are separate: `pos` is advanced *before* the (awaited) disk write so that a concurrent split can never hand out bytes this worker already holds in memory. `written` advances only *after* the write completes and is what gets checkpointed to the database.

#### 4.5.3 Hierarchical token-bucket limiter (`ratelimit.py`)

```python
# mydm/ratelimit.py
from __future__ import annotations

import asyncio
import time


class TokenBucket:
    """Async token bucket. rate_bps <= 0 means unlimited.
    Debt-based: callers take tokens immediately and sleep off any deficit, which keeps
    many concurrent workers fair without a wake-up queue."""

    def __init__(self, rate_bps: float = 0, burst: float | None = None):
        self._lock = asyncio.Lock()
        self.set_rate(rate_bps, burst)

    def set_rate(self, rate_bps: float, burst: float | None = None) -> None:
        self.rate = float(rate_bps)
        self.capacity = float(burst if burst is not None else max(self.rate, 256 * 1024))
        self._tokens = self.capacity
        self._t = time.monotonic()

    def _refill(self) -> None:
        now = time.monotonic()
        self._tokens = min(self.capacity, self._tokens + (now - self._t) * self.rate)
        self._t = now

    async def consume(self, n: int) -> None:
        if self.rate <= 0:
            return
        async with self._lock:
            self._refill()
            self._tokens -= n
            wait = -self._tokens / self.rate if self._tokens < 0 else 0.0
        if wait > 0:
            await asyncio.sleep(wait)


class LimiterChain:
    """Effective limit = the strictest of global -> queue -> job."""

    def __init__(self, *buckets: TokenBucket):
        self.buckets = [b for b in buckets if b is not None]

    async def consume(self, n: int) -> None:
        for b in self.buckets:
            await b.consume(n)
```

Time-window profiles (for example "08:00-18:00 limit to 2 MB/s") are implemented by a small background task that calls `bucket.set_rate(...)` at window boundaries. Quotas are tracked by adding `n` to the `quota_usage` row for the current period and either pausing the queue or lowering the bucket rate when the limit is crossed.

#### 4.5.4 HTTP client factory & capability probe (`http_client.py`, `probe.py`)

```python
# mydm/http_client.py
from __future__ import annotations

import httpx


def make_client(cfg, *, proxy: str | None = None, verify: bool | str = True,
                cookies: httpx.Cookies | None = None, pool: int = 8) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        http2=False,                       # separate TCP connections per segment (see 1.3)
        follow_redirects=True,
        max_redirects=20,
        timeout=httpx.Timeout(connect=cfg.connect_timeout, read=cfg.read_timeout,
                              write=30.0, pool=60.0),
        limits=httpx.Limits(max_connections=pool, max_keepalive_connections=pool,
                            keepalive_expiry=30.0),
        headers={"User-Agent": cfg.user_agent, "Accept-Encoding": "identity", "Accept": "*/*"},
        proxy=proxy,                       # httpx >= 0.26; use `proxies=` on older versions
        verify=verify,
        cookies=cookies,
    )
```

```python
# mydm/probe.py
from __future__ import annotations

import re
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

import httpx

from .errors import (AuthRequired, FatalHTTP, NeedsRefresh, ProtocolError,
                     RangeNotSatisfiable, RetryableHTTP)

CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.I)
UNSAT_RE = re.compile(r"^bytes\s+\*/(\d+)$", re.I)          # on 416
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        dt = parsedate_to_datetime(value)
        return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def classify_status(status: int, headers: dict[str, str]) -> None:
    """Raise a typed error for non-success statuses."""
    if status in (401, 407):
        raise AuthRequired(f"HTTP {status}")
    if status in (403, 410):
        raise NeedsRefresh(f"HTTP {status}")
    if status == 416:
        raise RangeNotSatisfiable("HTTP 416")
    if status in RETRYABLE_STATUS:
        raise RetryableHTTP(f"HTTP {status}", parse_retry_after(headers.get("retry-after")))
    if status >= 400:
        raise FatalHTTP(f"HTTP {status}")


@dataclass
class ProbeResult:
    final_url: str
    status: int
    total_size: int | None
    ranges_ok: bool
    etag: str | None
    last_modified: str | None
    content_type: str | None
    headers: dict[str, str] = field(default_factory=dict)
    first_bytes: bytes = b""

    @property
    def etag_is_strong(self) -> bool:
        return bool(self.etag) and not self.etag.startswith("W/")


async def probe(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> ProbeResult:
    req_headers = {**headers, "Range": "bytes=0-0"}
    async with client.stream("GET", url, headers=req_headers) as r:
        hdrs = {k.lower(): v for k, v in r.headers.items()}
        if r.status_code >= 400 and r.status_code != 416:
            classify_status(r.status_code, hdrs)

        total: int | None = None
        ranges_ok = False

        if r.status_code == 206:
            m = CONTENT_RANGE_RE.match(hdrs.get("content-range", "").strip())
            if not m or int(m[1]) != 0:
                raise ProtocolError(f"bad Content-Range: {hdrs.get('content-range')!r}")
            total = None if m[3] == "*" else int(m[3])
            ranges_ok = total is not None
        elif r.status_code == 200:
            cl = hdrs.get("content-length")
            total = int(cl) if cl and cl.isdigit() else None
            ranges_ok = False                       # server ignored Range
        elif r.status_code == 416:
            # Likely an empty (zero-byte) resource. Verify via plain GET in the caller.
            m = UNSAT_RE.match(hdrs.get("content-range", "").strip())
            total = int(m[1]) if m else 0
        else:
            raise ProtocolError(f"unexpected probe status {r.status_code}")

        first = b""
        async for chunk in r.aiter_raw(1024):
            first += chunk
            if len(first) >= 512:
                break                                # stop early; do NOT download the body

        return ProbeResult(
            final_url=str(r.url),
            status=r.status_code,
            total_size=total,
            ranges_ok=ranges_ok,
            etag=hdrs.get("etag"),
            last_modified=hdrs.get("last-modified"),
            content_type=hdrs.get("content-type"),
            headers=hdrs,
            first_bytes=first[:512],
        )
```

> **Header decoding note:** `httpx` exposes `headers` as `str`, decoding bytes as ASCII/UTF-8 with a Latin-1 fallback. For maximum fidelity with odd `Content-Disposition` values, also keep `r.headers.raw` (a list of `(bytes, bytes)`) and decode yourself where needed (see 3.2).

#### 4.5.5 Disk writer (`writer.py`)

```python
# mydm/writer.py
from __future__ import annotations

import os
import shutil


def preflight_space(path_dir: str, needed: int, margin: int = 64 * 1024 * 1024) -> None:
    from .errors import InsufficientSpace
    free = shutil.disk_usage(path_dir).free
    if needed and free < needed + margin:
        raise InsufficientSpace(f"need {needed + margin} bytes, only {free} free in {path_dir}")


def preallocate(path: str, total: int, mode: str = "sparse") -> None:
    """mode: none | sparse | full"""
    with open(path, "wb") as f:
        if mode == "none" or total <= 0:
            return
        if mode == "full" and hasattr(os, "posix_fallocate"):
            os.posix_fallocate(f.fileno(), 0, total)       # Linux; macOS/Windows fall through
        else:
            f.truncate(total)                              # sparse on NTFS/ext4/APFS


class OffsetWriter:
    """One unbuffered handle per worker; each worker writes to disjoint offsets,
    so no cross-worker locking is required. (os.pwrite is not available on Windows.)"""

    def __init__(self, path: str):
        self.path = path
        self._handles: dict[str, object] = {}

    def open_for(self, worker_id: str):
        f = open(self.path, "r+b", buffering=0)
        self._handles[worker_id] = f
        return f

    def close_for(self, worker_id: str) -> None:
        f = self._handles.pop(worker_id, None)
        if f:
            f.close()

    @staticmethod
    def write_at(f, offset: int, data: bytes) -> None:
        f.seek(offset)
        f.write(data)

    def sync(self) -> None:
        """Flush file data to stable storage. Called from a thread at checkpoints."""
        with open(self.path, "r+b") as f:
            f.flush()
            os.fsync(f.fileno())

    def close_all(self) -> None:
        for wid in list(self._handles):
            self.close_for(wid)
```

#### 4.5.6 Segment worker (`worker.py`)

Each worker loops: acquire a segment (pending or stolen), request exactly `[pos, end]`, **validate the response**, stream into a buffer, claim → write → commit, and retry with backoff on transient failures. The retry counter resets whenever progress was made, so a flaky but progressing connection is never abandoned.

```python
# mydm/worker.py
from __future__ import annotations

import asyncio
import random

import httpx

from .errors import (FileChanged, NeedsRefresh, ProtocolError, RangeIgnored,
                     RetryableError, ShortBody)
from .probe import CONTENT_RANGE_RE, classify_status
from .segments import Segment
from .writer import OffsetWriter

READ_CHUNK = 64 * 1024
FLUSH_BYTES = 256 * 1024


def backoff_delay(attempt: int, base: float, cap: float, retry_after: float | None = None) -> float:
    exp = min(cap, base * (2 ** (attempt - 1)))
    delay = random.uniform(exp / 2, exp)                 # "equal jitter"
    if retry_after:
        delay = max(delay, min(retry_after, cap * 2))    # honor Retry-After, bounded
    return delay


class Worker:
    def __init__(self, runner, wid: str):
        self.r = runner
        self.wid = wid
        self.retire = False        # set by the adaptive controller to wind a worker down

    async def run(self) -> None:
        r = self.r
        f = r.writer.open_for(self.wid)
        try:
            while not self.retire:
                seg = r.segments.acquire(self.wid)
                if seg is None:
                    return
                try:
                    await self._do_segment(seg, f)
                except BaseException:
                    r.segments.release(seg)              # cancelled or failed: resume from watermark
                    raise
        finally:
            r.writer.close_for(self.wid)

    # ---------- one segment, with retries ----------
    async def _do_segment(self, seg: Segment, f) -> None:
        r, cfg = self.r, self.r.cfg
        attempt, reresolved = 0, False
        while seg.written <= seg.end:
            before = seg.written
            try:
                await self._fetch(seg, f)
            except (RetryableError, httpx.TransportError) as e:
                if seg.written > before:
                    attempt = 0                          # made progress: not a "failed" attempt
                attempt += 1
                if attempt > cfg.max_retries:
                    raise
                r.note_retry(self.wid, e)
                await asyncio.sleep(backoff_delay(attempt, cfg.backoff_base, cfg.backoff_max,
                                                  getattr(e, "retry_after", None)))
            except NeedsRefresh:
                # Signed redirect target may have expired: re-resolve from the ORIGINAL url once.
                if reresolved or not await r.reresolve():
                    raise
                reresolved = True
        r.segments.complete(seg)

    # ---------- a single HTTP request ----------
    async def _fetch(self, seg: Segment, f) -> None:
        r = self.r
        headers = dict(r.request_headers)
        sent_if_range = False

        if r.ranges_ok:
            seg.pos = seg.written                        # re-claim from the durable watermark
            if seg.pos > seg.end:
                return
            headers["Range"] = f"bytes={seg.pos}-{seg.end}"
            if r.if_range:
                headers["If-Range"] = r.if_range
                sent_if_range = True
        else:
            seg.pos = seg.written = seg.start            # no resume possible: restart this stream

        async with r.client.stream("GET", r.request_url, headers=headers) as resp:
            self._validate(resp, seg, sent_if_range)
            buf = bytearray()
            async for chunk in resp.aiter_raw(READ_CHUNK):
                await r.limiter.consume(len(chunk))
                n = r.segments.claim(seg, len(chunk))
                if n == 0:                               # our tail was stolen by a split
                    break
                buf += chunk[:n]
                r.meter.add(n)
                if len(buf) >= FLUSH_BYTES or seg.pos > seg.end:
                    await self._flush(seg, f, buf)
                if seg.pos > seg.end:
                    break
            if buf:
                await self._flush(seg, f, buf)

        if seg.written <= seg.end:
            raise ShortBody(f"body ended early at {seg.written} (< {seg.end})")

    async def _flush(self, seg: Segment, f, buf: bytearray) -> None:
        data = bytes(buf)
        buf.clear()
        fut = asyncio.ensure_future(asyncio.to_thread(OffsetWriter.write_at, f, seg.written, data))
        try:
            await asyncio.shield(fut)
        except asyncio.CancelledError:
            await fut                                    # let the in-flight write finish so the
            self.r.segments.commit(seg, len(data))       # handle is not closed underneath it
            raise
        self.r.segments.commit(seg, len(data))

    # ---------- response validation (Section 1.2.5) ----------
    def _validate(self, resp: httpx.Response, seg: Segment, sent_if_range: bool) -> None:
        r = self.r
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        st = resp.status_code

        if st == 206:
            m = CONTENT_RANGE_RE.match(hdrs.get("content-range", "").strip())
            if not m:
                raise ProtocolError("206 without a valid Content-Range")
            if int(m[1]) != seg.pos:
                raise ProtocolError(f"misaligned range: asked {seg.pos}, server sent {m[1]}")
            if m[3] != "*" and r.total is not None and int(m[3]) != r.total:
                raise FileChanged("total size changed")
            self._check_validators(hdrs)
            return

        if st == 200:
            if sent_if_range:
                raise FileChanged("If-Range precondition failed: file changed upstream")
            whole = r.total is None or (seg.pos == 0 and seg.end == r.total - 1)
            if whole and not r.ranges_ok:
                self._check_validators(hdrs)
                return                                   # single-stream mode: 200 is expected
            raise RangeIgnored("server answered 200 to a ranged request")

        classify_status(st, hdrs)
        raise ProtocolError(f"unexpected status {st}")

    def _check_validators(self, hdrs: dict[str, str]) -> None:
        r = self.r
        etag = hdrs.get("etag")
        if r.etag_strong and etag and not etag.startswith("W/") and etag != r.etag:
            raise FileChanged("ETag changed")
        lm = hdrs.get("last-modified")
        if not r.etag_strong and r.last_modified and lm and lm != r.last_modified:
            raise FileChanged("Last-Modified changed")
```

#### 4.5.7 Download runner: prepare → transfer → finalize (`runner.py`)

```python
# mydm/runner.py
from __future__ import annotations

import asyncio
import os
import shutil
import time
from collections import deque

from . import postprocess
from .categories import CategoryRouter
from .errors import (FileChanged, NeedsRefresh, PydmError, ProtocolError)
from .filenames import resolve_filename, unique_path
from .http_client import make_client
from .probe import probe
from .segments import SegmentMap
from .worker import Worker
from .writer import OffsetWriter, preallocate, preflight_space


def initial_connections(total: int, max_conn: int, min_split: int) -> int:
    if total < 1 * 1024 * 1024:
        return 1
    return max(1, min(max_conn, total // min_split))


class SpeedMeter:
    def __init__(self, window: float = 4.0):
        self.window, self._s = window, deque()

    def add(self, n: int) -> None:
        now = time.monotonic()
        self._s.append((now, n))
        self._trim(now)

    def _trim(self, now: float) -> None:
        while self._s and now - self._s[0][0] > self.window:
            self._s.popleft()

    @property
    def bps(self) -> float:
        now = time.monotonic()
        self._trim(now)
        if not self._s:
            return 0.0
        span = max(0.5, now - self._s[0][0])
        return sum(n for _, n in self._s) / span


class DownloadRunner:
    def __init__(self, job, *, cfg, store, limiter, bus, router: CategoryRouter):
        self.job, self.cfg, self.store, self.limiter, self.bus, self.router = job, cfg, store, limiter, bus, router
        self.segments: SegmentMap | None = None
        self.writer: OffsetWriter | None = None
        self.client = None
        self.meter = SpeedMeter()
        self.stop_reason: str | None = None          # "pause" | "cancel" (set by the Engine)
        self._workers: list[tuple[Worker, asyncio.Task]] = []
        self._rr_lock = asyncio.Lock()
        self._last_rr = 0.0
        self.retries = 0

    # ---- facts workers rely on ----
    @property
    def total(self): return self.job.total_size
    @property
    def ranges_ok(self): return bool(self.job.supports_ranges and self.job.total_size)
    @property
    def etag(self): return self.job.etag
    @property
    def etag_strong(self): return bool(self.job.etag) and not self.job.etag.startswith("W/")
    @property
    def last_modified(self): return self.job.last_modified
    @property
    def request_url(self): return self.job.effective_url or self.job.url
    @property
    def request_headers(self): return self.job.headers
    @property
    def if_range(self): return self.job.etag if self.etag_strong else self.job.last_modified
    @property
    def max_workers(self): return self.job.max_connections

    def note_retry(self, wid, exc): self.retries += 1

    # ---- main lifecycle ----
    async def run(self) -> None:
        job = self.job
        jar = postprocess.build_cookie_jar(job.cookies)
        async with make_client(self.cfg, proxy=self.cfg.proxy_url, cookies=jar,
                               pool=job.max_connections + 2) as client:
            self.client = client
            try:
                self._set("probing")
                if self.segments is None:
                    await self._prepare()
                else:
                    await self._revalidate()
                self.writer = OffsetWriter(job.temp_path)
                self._set("downloading")
                if job.total_size is None:
                    await self._transfer_unknown_size()
                elif job.total_size > 0:
                    await self._transfer()
                self._set("finalizing")
                await self._finalize()
                self._set("completed")
            except asyncio.CancelledError:
                await self._safe_checkpoint()
                if self.stop_reason == "cancel":
                    await asyncio.to_thread(self._delete_part)
                    self._set("cancelled")
                else:
                    self._set("paused")
                raise
            except NeedsRefresh as e:
                await self._safe_checkpoint(); self._fail("needs_refresh", e)
            except FileChanged as e:
                await self._safe_checkpoint(); self._fail("file_changed", e)
            except PydmError as e:
                await self._safe_checkpoint(); self._fail("failed", e)
            except Exception as e:                      # never let a bug leave a zombie "downloading"
                await self._safe_checkpoint(); self._fail("failed", e, code="UNEXPECTED")
            finally:
                if self.writer:
                    self.writer.close_all()

    # ---- 1) prepare: probe, name, route, preflight, plan ----
    async def _prepare(self) -> None:
        job = self.job
        pr = await probe(self.client, job.url, job.headers)
        job.effective_url, job.total_size = pr.final_url, pr.total_size
        job.supports_ranges = pr.ranges_ok
        job.etag, job.last_modified, job.content_type = pr.etag, pr.last_modified, pr.content_type

        name = resolve_filename(headers=pr.headers, request_url=job.url, final_url=pr.final_url,
                                browser_hint=job.filename_hint, first_bytes=pr.first_bytes,
                                user_override=job.user_filename)
        category, directory = self.router.route(name.filename, pr.content_type, job.url,
                                                pr.total_size, forced_dir=job.forced_dir)
        job.category, job.dest_dir = category, directory
        os.makedirs(job.dest_dir, exist_ok=True)
        job.filename = os.path.basename(unique_path(job.dest_dir, name.filename))
        job.temp_path = os.path.join(job.dest_dir, ".mydm", f"{job.id}.part")
        os.makedirs(os.path.dirname(job.temp_path), exist_ok=True)

        if job.total_size:
            preflight_space(os.path.dirname(job.temp_path), job.total_size)
            preallocate(job.temp_path, job.total_size, self.cfg.preallocate)
            if self.ranges_ok:
                n = initial_connections(job.total_size, job.max_connections, self.cfg.min_split_bytes)
                self.segments = SegmentMap.create(job.total_size, n, self.cfg.min_split_bytes)
            else:                                         # single stream: never split
                self.segments = SegmentMap.create(job.total_size, 1, job.total_size + 1)
        else:
            self.segments = SegmentMap(0, 1)              # unknown size: no segment plan

        await self.store.save_job(job)
        await self.store.save_segments(job.id, self.segments.snapshot(), 0)

    # ---- 1b) resume path: re-validate before trusting stored segments ----
    async def _revalidate(self) -> None:
        job = self.job
        pr = await probe(self.client, job.url, job.headers)   # raises NeedsRefresh on 403/410
        if job.total_size is not None and pr.total_size != job.total_size:
            raise FileChanged(f"size {job.total_size} -> {pr.total_size}")
        if job.etag and pr.etag and not job.etag.startswith("W/") and pr.etag != job.etag:
            raise FileChanged("strong ETag changed while paused")
        if job.last_modified and pr.last_modified and pr.last_modified != job.last_modified and not job.etag:
            raise FileChanged("Last-Modified changed while paused")
        job.effective_url = pr.final_url
        if not os.path.exists(job.temp_path):
            raise FileChanged("temporary file is missing")

    async def reresolve(self) -> bool:
        async with self._rr_lock:
            if time.monotonic() - self._last_rr < 10:     # another worker just did it
                return True
            try:
                pr = await probe(self.client, self.job.url, self.job.headers)
            except PydmError:
                return False
            if pr.total_size != self.job.total_size:
                return False
            self.job.effective_url = pr.final_url
            self._last_rr = time.monotonic()
            return True

    # ---- 2) transfer ----
    def spawn_worker(self) -> None:
        w = Worker(self, f"w{len(self._workers)}")
        self._workers.append((w, asyncio.create_task(w.run())))

    async def _transfer(self) -> None:
        # Adaptive mode ramps up from a few connections; otherwise open them all immediately.
        start_n = min(4, self.job.max_connections) if self.cfg.adaptive else self.job.max_connections
        for _ in range(start_n):
            self.spawn_worker()
        aux = [asyncio.create_task(self._checkpoint_loop()), asyncio.create_task(self._progress_loop())]
        if self.cfg.adaptive and self.ranges_ok:
            from .adaptive import AdaptiveController
            aux.append(asyncio.create_task(AdaptiveController(self).run()))
        try:
            while True:
                tasks = [t for _, t in self._workers]
                for t in tasks:
                    if t.done() and not t.cancelled() and t.exception():
                        raise t.exception()
                pending = {t for t in tasks if not t.done()}
                if not pending:
                    break
                await asyncio.wait(pending, timeout=0.5, return_when=asyncio.FIRST_EXCEPTION)
            if not self.segments.is_complete:
                raise ProtocolError("all workers exited but segments are incomplete")
        finally:
            for t in [t for _, t in self._workers] + aux:
                t.cancel()
            await asyncio.gather(*[t for _, t in self._workers], *aux, return_exceptions=True)
            self._workers.clear()
            await self._safe_checkpoint()

    async def _transfer_unknown_size(self) -> None:
        """No Content-Length (chunked/live): sequential, not resumable."""
        job, written = self.job, 0
        with open(job.temp_path, "wb") as f:
            async with self.client.stream("GET", self.request_url, headers=job.headers) as resp:
                if resp.status_code != 200:
                    from .probe import classify_status
                    classify_status(resp.status_code, dict(resp.headers))
                async for chunk in resp.aiter_raw(64 * 1024):
                    await self.limiter.consume(len(chunk))
                    await asyncio.to_thread(f.write, chunk)
                    written += len(chunk)
                    self.meter.add(len(chunk))
        job.total_size = job.bytes_downloaded = written
        self.segments = SegmentMap.create(written, 1, written + 1) if written else SegmentMap(0, 1)

    # ---- checkpointing: snapshot -> fsync -> DB (this order is the crash-safety rule) ----
    async def _checkpoint(self) -> None:
        if not self.segments or not self.writer:
            return
        snap = self.segments.snapshot()                   # 1) record watermarks
        done = self.segments.bytes_done
        await asyncio.to_thread(self.writer.sync)         # 2) make those bytes durable
        self.job.bytes_downloaded = done
        await self.store.save_segments(self.job.id, snap, done)   # 3) only then persist

    async def _safe_checkpoint(self) -> None:
        try:
            await asyncio.shield(self._checkpoint())
        except Exception:
            pass

    async def _checkpoint_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.checkpoint_interval)
            await self._checkpoint()

    async def _progress_loop(self) -> None:
        while True:
            await asyncio.sleep(0.5)
            total, done = self.job.total_size or 0, self.segments.bytes_done if self.segments else 0
            speed = self.meter.bps
            self.bus.publish({"type": "progress", "id": self.job.id, "done": done, "total": total,
                              "speed": speed, "eta": ((total - done) / speed) if speed and total else None,
                              "workers": sum(1 for _, t in self._workers if not t.done()),
                              "segments": [(s.start, s.end, s.written, s.status.value)
                                           for s in self.segments.segments]})

    # ---- 3) finalize ----
    async def _finalize(self) -> None:
        job = self.job
        size = os.path.getsize(job.temp_path)
        if job.total_size is not None and size != job.total_size:
            raise ProtocolError(f"size mismatch: file {size} != expected {job.total_size}")
        await asyncio.to_thread(self.writer.sync)
        self.writer.close_all()
        if job.expected_hash:
            ok, digest = await asyncio.to_thread(postprocess.verify_hash, job.temp_path, job.expected_hash)
            job.hash_result = digest
            if not ok:
                raise ProtocolError(f"hash mismatch: got {digest}")
        final = unique_path(job.dest_dir, job.filename)   # re-check: something may have appeared
        await asyncio.to_thread(shutil.move, job.temp_path, final)
        job.filename = os.path.basename(final)
        await asyncio.to_thread(postprocess.mark_of_the_web, final, job.referrer or "", job.url)
        await asyncio.to_thread(postprocess.run_post_actions, final, self.cfg)
        job.bytes_downloaded = os.path.getsize(final)

    # ---- helpers ----
    def _delete_part(self) -> None:
        try:
            os.remove(self.job.temp_path)
        except OSError:
            pass

    def _set(self, status: str, **extra) -> None:
        self.job.status = status
        self.job.updated_at = time.time()
        self.bus.publish({"type": "status", "id": self.job.id, "status": status, **extra})
        asyncio.get_running_loop().create_task(self.store.save_job(self.job))

    def _fail(self, status: str, exc: Exception, code: str | None = None) -> None:
        self.job.error_message = str(exc)
        self.job.error_code = code or getattr(exc, "code", "ERROR")
        self._set(status, error=self.job.error_message, code=self.job.error_code)
```

#### 4.5.8 Models, persistence & the Engine (`models.py`, `db.py`, `engine.py`)

```python
# mydm/models.py
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

ACTIVE_STATES = {"probing", "downloading", "finalizing"}
TERMINAL_STATES = {"completed", "cancelled"}


@dataclass
class Job:
    url: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    effective_url: str | None = None
    filename: str = ""
    filename_hint: str | None = None      # from the browser
    user_filename: str | None = None      # explicit override from the File Info dialog
    forced_dir: str | None = None         # explicit destination from the user
    dest_dir: str = ""
    temp_path: str = ""
    category: str = "General"
    queue_name: str = "Main"
    priority: int = 0
    speed_limit_bps: int | None = None     # per-job cap, None = inherit
    status: str = "queued"
    total_size: int | None = None
    supports_ranges: bool = False
    etag: str | None = None
    last_modified: str | None = None
    content_type: str | None = None
    headers: dict[str, str] = field(default_factory=dict)   # Referer, User-Agent, custom (NOT secrets)
    cookies: list[dict] = field(default_factory=list)       # loaded from job_secrets
    max_connections: int = 8
    bytes_downloaded: int = 0
    expected_hash: str | None = None      # "sha256:<hex>"
    hash_result: str | None = None
    referrer: str | None = None
    paused_by_schedule: bool = False
    error_message: str | None = None
    error_code: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
```

```python
# mydm/db.py  (condensed: shows the contract the runner depends on)
from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import asdict


class Store:
    def __init__(self, path: str):
        self.path = path
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._lock = asyncio.Lock()          # serialize writers; SQLite has one writer anyway

    # All methods hop to a thread so the event loop never blocks on disk.
    async def save_job(self, job) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save_job, job)

    def _save_job(self, job) -> None:
        d = asdict(job)
        secrets = {"cookies_json": json.dumps(d.pop("cookies"))}
        headers_json = json.dumps(d.pop("headers"))
        cols = ",".join(d) + ",headers_json"
        marks = ",".join("?" * (len(d) + 1))
        self._conn.execute(f"INSERT OR REPLACE INTO downloads ({cols}) VALUES ({marks})",
                           [*d.values(), headers_json])
        self._conn.execute("INSERT OR REPLACE INTO job_secrets (download_id, cookies_json) VALUES (?,?)",
                           (job.id, secrets["cookies_json"]))

    async def save_segments(self, job_id: str, snapshot: list[tuple], bytes_done: int) -> None:
        async with self._lock:
            await asyncio.to_thread(self._save_segments, job_id, snapshot, bytes_done)

    def _save_segments(self, job_id, snapshot, bytes_done) -> None:
        c = self._conn
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("DELETE FROM segments WHERE download_id=?", (job_id,))
            c.executemany(
                "INSERT INTO segments (id, download_id, start_byte, end_byte, current_byte, status) "
                "VALUES (?,?,?,?,?,?)",
                [(sid, job_id, s, e, cur, st) for (sid, s, e, cur, st) in snapshot])
            c.execute("UPDATE downloads SET bytes_downloaded=?, updated_at=strftime('%s','now') WHERE id=?",
                      (bytes_done, job_id))
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise

    async def load_segments(self, job_id: str) -> list[tuple]:
        def q():
            return self._conn.execute(
                "SELECT id,start_byte,end_byte,current_byte,status FROM segments "
                "WHERE download_id=? ORDER BY start_byte", (job_id,)).fetchall()
        return await asyncio.to_thread(q)
    # load_jobs(), delete_job(), history queries, migrations: straightforward SELECT/DELETE wrappers
```

> **Schema/model alignment:** `_save_job` writes one column per `Job` field, so the `downloads` table must contain a column for every field of `Job` (`filename_hint`, `user_filename`, `forced_dir`, `paused_by_schedule`, `expected_hash`, `hash_result`, `speed_limit_bps`, `error_code`, and so on). Add them in the extended migration (4.4.2), or switch to an explicit column list. A mismatch fails loudly at the first insert, which is the behavior you want.

```python
# mydm/engine.py
from __future__ import annotations

import asyncio
import hashlib

from .categories import CategoryRouter
from .models import ACTIVE_STATES, Job
from .queues import QueueManager
from .ratelimit import LimiterChain, TokenBucket
from .runner import DownloadRunner
from .segments import SegmentMap


class EventBus:
    def __init__(self):
        self._subs: set[asyncio.Queue] = set()

    def subscribe(self, maxsize: int = 500) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, event: dict) -> None:
        for q in list(self._subs):
            if q.full():                       # slow consumer: drop the oldest, keep the newest
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(event)


class Engine:
    def __init__(self, cfg, store):
        self.cfg, self.store = cfg, store
        self.bus = EventBus()
        self.jobs: dict[str, Job] = {}
        self.runners: dict[str, DownloadRunner] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.global_bucket = TokenBucket(cfg.global_bps)
        self.queue_buckets: dict[str, TokenBucket] = {q.name: TokenBucket(q.speed_limit_bps or 0) for q in cfg.queues}
        self.router = CategoryRouter(cfg.categories, cfg.default_save_dir)
        self.queues = QueueManager(self)
        self.power_cancelled = False          # set by the UI to abort a pending power action

    # ---------- lifecycle ----------
    async def start(self) -> None:
        for job in await self.store.load_jobs():
            if job.status in ACTIVE_STATES:          # crashed mid-download: treat as interrupted
                job.status = "paused"
            self.jobs[job.id] = job
        asyncio.create_task(self.queues.loop())

    async def shutdown(self) -> None:
        await asyncio.gather(*(self.pause(j) for j in list(self.tasks)), return_exceptions=True)

    # ---------- commands ----------
    async def add(self, spec: dict) -> Job:
        job = Job(url=spec["url"], headers=spec.get("headers", {}), cookies=spec.get("cookies", []),
                  filename_hint=spec.get("filename_hint"), referrer=spec.get("referrer"),
                  queue_name=spec.get("queue", "Main"), forced_dir=spec.get("dest_dir"),
                  max_connections=spec.get("connections", self.cfg.max_connections),
                  expected_hash=spec.get("hash"), user_filename=spec.get("filename"))
        job.dest_dir = job.forced_dir or self.cfg.default_save_dir
        dup = self._find_duplicate(job)
        if dup and spec.get("on_duplicate", "reject") == "reject":
            raise ValueError(f"duplicate of job {dup.id} ({dup.status})")
        self.jobs[job.id] = job
        await self.store.save_job(job)
        self.bus.publish({"type": "added", "id": job.id})
        return job

    def _find_duplicate(self, job: Job) -> Job | None:
        h = hashlib.sha256(job.url.encode()).hexdigest()
        for j in self.jobs.values():
            if j.status not in ("completed", "cancelled", "failed") and hashlib.sha256(j.url.encode()).hexdigest() == h:
                return j
        return None

    async def start_job(self, job_id: str) -> None:
        job = self.jobs[job_id]
        if job_id in self.tasks:
            return
        chain = LimiterChain(self.global_bucket, self.queue_buckets.get(job.queue_name),
                             TokenBucket(job.speed_limit_bps) if job.speed_limit_bps else None)
        runner = DownloadRunner(job, cfg=self.cfg, store=self.store, limiter=chain,
                                bus=self.bus, router=self.router)
        rows = await self.store.load_segments(job_id) if job.total_size else []
        if rows:                                      # resuming: restore the plan, do not re-plan
            runner.segments = SegmentMap.restore(job.total_size, self.cfg.min_split_bytes, rows)
        self.runners[job_id] = runner
        task = asyncio.create_task(runner.run(), name=f"job-{job_id}")
        self.tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: (self.tasks.pop(jid, None), self.runners.pop(jid, None)))

    async def pause(self, job_id: str, reason: str = "user") -> None:
        task, runner = self.tasks.get(job_id), self.runners.get(job_id)
        if task and runner:
            runner.stop_reason = "pause"
            self.jobs[job_id].paused_by_schedule = (reason == "schedule")
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        elif self.jobs[job_id].status == "queued":
            self.jobs[job_id].status = "paused"

    async def resume(self, job_id: str) -> None:
        job = self.jobs[job_id]
        job.paused_by_schedule = False
        if job.status in ("paused", "failed", "needs_refresh", "file_changed"):
            job.status = "queued"                     # QueueManager admits it (respects limits)
            await self.store.save_job(job)

    async def cancel(self, job_id: str) -> None:
        task, runner = self.tasks.get(job_id), self.runners.get(job_id)
        if task and runner:
            runner.stop_reason = "cancel"
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        else:
            self.jobs[job_id].status = "cancelled"
            await self.store.save_job(self.jobs[job_id])

    async def refresh_url(self, job_id: str, new_url: str) -> None:
        """Expired signed link: swap the URL, keep segments, continue from existing offsets."""
        job = self.jobs[job_id]
        job.url, job.effective_url = new_url, None
        await self.resume(job_id)
```

#### 4.5.9 Queue manager, scheduler windows & power actions (`queues.py`)

```python
# mydm/queues.py
from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import datetime, time as dtime

from .models import ACTIVE_STATES


def in_window(windows: list[dict] | None, now: datetime) -> bool:
    """windows: [{"days":[0..6] (Mon=0), "start":"01:00", "end":"06:00"}]. Empty/None = always open.
    Supports overnight windows (start > end)."""
    if not windows:
        return True
    for w in windows:
        h1, m1 = map(int, w["start"].split(":"))
        h2, m2 = map(int, w["end"].split(":"))
        start, end, t = dtime(h1, m1), dtime(h2, m2), now.time()
        days = w.get("days", range(7))
        if start <= end:
            if now.weekday() in days and start <= t < end:
                return True
        else:                                           # overnight, e.g. 22:00 -> 06:00
            if (now.weekday() in days and t >= start) or \
               ((now.weekday() - 1) % 7 in days and t < end):
                return True
    return False


POWER_COMMANDS = {
    "win32":  {"sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
               "hibernate": ["shutdown", "/h"],
               "shutdown": ["shutdown", "/s", "/t", "0"]},
    "darwin": {"sleep": ["pmset", "sleepnow"],
               "shutdown": ["osascript", "-e", 'tell app "System Events" to shut down']},
    "linux":  {"sleep": ["systemctl", "suspend"],
               "hibernate": ["systemctl", "hibernate"],
               "shutdown": ["systemctl", "poweroff"]},
}


async def power_action(engine, action: str, grace: int = 60) -> None:
    """Visible, cancelable countdown first; list-form argv (no shell)."""
    if action in ("none", "", None):
        return
    for remaining in range(grace, 0, -1):
        engine.bus.publish({"type": "power_pending", "action": action, "seconds": remaining})
        if engine.power_cancelled:
            engine.power_cancelled = False
            return
        await asyncio.sleep(1)
    cmd = POWER_COMMANDS.get(sys.platform, {}).get(action)
    if cmd:
        subprocess.Popen(cmd)


class QueueManager:
    def __init__(self, engine):
        self.e = engine
        self._had_work: dict[str, bool] = {}

    async def loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self.tick()
            except Exception:
                self.e.bus.publish({"type": "error", "where": "queue_tick"})

    async def tick(self) -> None:
        now = datetime.now()
        for q in self.e.cfg.queues:
            if not q.enabled:
                continue
            jobs = [j for j in self.e.jobs.values() if j.queue_name == q.name]
            running = [j for j in jobs if j.status in ACTIVE_STATES]

            if not in_window(q.schedule, now):          # window closed: pause what is running
                for j in running:
                    await self.e.pause(j.id, reason="schedule")
                continue

            waiting = sorted((j for j in jobs if j.status == "queued" or
                              (j.status == "paused" and j.paused_by_schedule)),
                             key=lambda j: (-j.priority, j.created_at))
            slots = q.max_concurrent - len(running)
            for j in waiting[:max(0, slots)]:
                if self._host_slots_ok(j):
                    await self.e.start_job(j.id)

            busy = bool(running or waiting)
            if busy:
                self._had_work[q.name] = True
            elif self._had_work.pop(q.name, False):     # queue just drained
                asyncio.create_task(power_action(self.e, q.on_complete))

    def _host_slots_ok(self, job) -> bool:
        from urllib.parse import urlsplit
        host = urlsplit(job.url).hostname
        used = sum(r.job.max_connections for r in self.e.runners.values()
                   if urlsplit(r.job.url).hostname == host)
        return used + job.max_connections <= self.e.cfg.max_connections_per_host * 2
```

#### 4.5.10 Adaptive connection controller (`adaptive.py`)

Opening the maximum number of connections is wasteful when the link is already saturated and rude when the server limits connections. This controller **hill-climbs**: add connections while aggregate throughput keeps improving, stop when it plateaus.

```python
# mydm/adaptive.py
from __future__ import annotations

import asyncio


class AdaptiveController:
    def __init__(self, runner, interval: float = 5.0, min_gain: float = 0.10, step: int = 2):
        self.r, self.interval, self.min_gain, self.step = runner, interval, min_gain, step

    async def run(self) -> None:
        r = self.r
        prev: float | None = None
        plateau = False
        await asyncio.sleep(self.interval)               # let TCP slow-start settle first
        while True:
            alive = sum(1 for _, t in r._workers if not t.done())
            speed = r.meter.bps
            can_grow = alive < r.max_workers and self._work_available()
            if can_grow and not plateau:
                if prev is None or speed >= prev * (1 + self.min_gain):
                    for _ in range(min(self.step, r.max_workers - alive)):
                        r.spawn_worker()
                    prev = speed
                else:
                    plateau = True                       # more connections stopped helping
            else:
                prev = speed
            await asyncio.sleep(self.interval)

    def _work_available(self) -> bool:
        segs = self.r.segments
        return any(s.unclaimed >= 2 * segs.min_split for s in segs.segments if s.status.value == "active") \
            or any(s.status.value == "pending" for s in segs.segments)
```

Extensions to consider: back off (retire workers via `Worker.retire = True`) when a burst of `429`/`503`/resets follows a ramp-up, and remember the per-host cap discovered for future jobs.

#### 4.5.11 Category router (`categories.py`)

```python
# mydm/categories.py
from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass
class CategoryRule:
    category: str
    directory: str                       # relative names are joined to the default save dir
    extensions: set[str] = field(default_factory=set)       # without dots, lowercase
    mime_prefixes: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()        # glob patterns, e.g. "*.github.com"
    url_regex: str | None = None
    min_size: int | None = None
    max_size: int | None = None


DEFAULT_RULES = [
    CategoryRule("Compressed", "Compressed", {"zip", "rar", "7z", "gz", "tar", "bz2", "xz", "zst", "iso"}),
    CategoryRule("Documents", "Documents", {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "epub", "csv"}),
    CategoryRule("Music", "Music", {"mp3", "flac", "wav", "aac", "m4a", "ogg", "opus"}, ("audio/",)),
    CategoryRule("Video", "Video", {"mp4", "mkv", "avi", "mov", "webm", "wmv", "flv", "ts"}, ("video/",)),
    CategoryRule("Programs", "Programs", {"exe", "msi", "dmg", "pkg", "deb", "rpm", "apk", "appimage"}),
    CategoryRule("Images", "Images", {"jpg", "jpeg", "png", "gif", "webp", "svg", "bmp", "tiff"}, ("image/",)),
]


class CategoryRouter:
    def __init__(self, rules: list[CategoryRule] | None, default_dir: str):
        self.rules = rules or DEFAULT_RULES
        self.default_dir = default_dir

    def route(self, filename: str, content_type: str | None, url: str, size: int | None,
              forced_dir: str | None = None) -> tuple[str, str]:
        if forced_dir:
            return "General", forced_dir
        ext = os.path.splitext(filename)[1].lstrip(".").lower()
        mime = (content_type or "").split(";")[0].strip().lower()
        host = (urlsplit(url).hostname or "").lower()
        for r in self.rules:                                  # ordered: first match wins
            if r.min_size is not None and (size is None or size < r.min_size):
                continue
            if r.max_size is not None and (size is None or size > r.max_size):
                continue
            checks = []
            if r.extensions:    checks.append(ext in r.extensions)
            if r.mime_prefixes: checks.append(mime.startswith(r.mime_prefixes))
            if r.domains:       checks.append(any(fnmatch.fnmatch(host, d) for d in r.domains))
            if r.url_regex:     checks.append(bool(re.search(r.url_regex, url)))
            if checks and any(checks):
                d = r.directory if os.path.isabs(r.directory) else os.path.join(self.default_dir, r.directory)
                return r.category, d
        return "General", self.default_dir
```

#### 4.5.12 Post-processing (`postprocess.py`)

```python
# mydm/postprocess.py
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time

import httpx


def build_cookie_jar(cookies: list[dict]) -> httpx.Cookies:
    """Import browser cookies as a real jar so domain/path/Secure rules are enforced,
    including after redirects to other hosts."""
    jar = httpx.Cookies()
    for c in cookies or []:
        jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
    return jar


def verify_hash(path: str, expected: str) -> tuple[bool, str]:
    algo, _, want = expected.partition(":")
    h = hashlib.new(algo.lower())
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(block)
    got = h.hexdigest()
    return got.lower() == want.strip().lower(), f"{algo}:{got}"


def mark_of_the_web(path: str, referrer: str, url: str) -> None:
    try:
        if os.name == "nt":                               # NTFS alternate data stream
            with open(path + ":Zone.Identifier", "w", encoding="ascii", errors="ignore") as f:
                f.write(f"[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl={referrer}\r\nHostUrl={url}\r\n")
        elif sys.platform == "darwin":
            ts = format(int(time.time()), "x")
            subprocess.run(["xattr", "-w", "com.apple.quarantine", f"0081;{ts};MyDM;", path],
                           check=False, capture_output=True)
        elif hasattr(os, "setxattr"):
            os.setxattr(path, b"user.xdg.origin.url", url.encode()[:1024])
    except OSError:
        pass                                              # best effort; never fail a completed download


def run_post_actions(path: str, cfg) -> None:
    if getattr(cfg, "av_command", None):
        argv = [a.replace("{path}", path) for a in cfg.av_command]     # list form: no shell, no injection
        rc = subprocess.run(argv, capture_output=True).returncode
        if rc != 0:
            quarantine = os.path.join(os.path.dirname(path), ".quarantine")
            os.makedirs(quarantine, exist_ok=True)
            os.replace(path, os.path.join(quarantine, os.path.basename(path)))
            raise RuntimeError(f"AV scanner flagged the file (exit {rc})")
```

### 4.6 Local Control API (FastAPI) & Live Events

The API is the contract every client uses: desktop UI, CLI, and the native-messaging host. Bind to loopback only, require a bearer token, and defend against **DNS rebinding** and cross-site WebSocket hijacking by validating `Host` and `Origin`.

| Method & path | Purpose | Body / notes |
| :--- | :--- | :--- |
| `POST /v1/downloads` | Add a job | `{url, headers?, cookies?, filename?, filename_hint?, referrer?, dest_dir?, queue?, connections?, hash?}` |
| `GET /v1/downloads` | List jobs | Query: `status`, `queue`, `q` (search), pagination |
| `GET /v1/downloads/{id}` | Job detail incl. segment map | |
| `POST /v1/downloads/{id}/pause` · `/resume` · `/cancel` | State control | |
| `PUT /v1/downloads/{id}/url` | Refresh an expired link | `{url}`; keeps segments |
| `PATCH /v1/downloads/{id}` | Per-job settings | `{connections?, speed_limit_bps?, queue?, priority?}` |
| `DELETE /v1/downloads/{id}` | Remove from list | `?delete_files=true` |
| `GET/PUT /v1/queues`, `/v1/categories`, `/v1/settings` | Configuration | |
| `POST /v1/power/cancel` | Abort a pending power action | |
| `WS /v1/events` | Live `status` / `progress` / `added` / `power_pending` events | First message must be `{"auth": "<token>"}` |

```python
# mydm/api.py
from __future__ import annotations

import asyncio
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator

ALLOWED_SCHEMES = {"http", "https", "ftp", "ftps", "sftp"}


class AddRequest(BaseModel):
    url: str
    headers: dict[str, str] = {}
    cookies: list[dict] = []
    filename: str | None = None
    filename_hint: str | None = None
    referrer: str | None = None
    dest_dir: str | None = None
    queue: str = "Main"
    connections: int | None = None
    hash: str | None = None

    @field_validator("url")
    @classmethod
    def _scheme(cls, v: str) -> str:
        if urlsplit(v).scheme.lower() not in ALLOWED_SCHEMES:     # no file:, javascript:, data:
            raise ValueError("unsupported URL scheme")
        return v

    @field_validator("connections")
    @classmethod
    def _conn(cls, v):
        if v is not None and not 1 <= v <= 32:
            raise ValueError("connections must be 1..32")
        return v


def create_app(engine, token: str, port: int) -> FastAPI:
    app = FastAPI(title="MyDM", docs_url=None, redoc_url=None, openapi_url=None)  # no docs on a local secret API
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # (Middleware must RETURN responses; an HTTPException raised here would surface as a 500.)
        # DNS-rebinding defense: a rebound hostname will not match
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"detail": "bad host"}, status_code=421)
        # CSRF/cross-site defense: browsers add Origin on cross-site fetches; we never expect one
        if request.headers.get("origin"):
            return JSONResponse({"detail": "cross-origin requests are not allowed"}, status_code=403)
        auth = request.headers.get("authorization", "")
        if not secrets.compare_digest(auth, f"Bearer {token}"):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    @app.post("/v1/downloads", status_code=201)
    async def add(req: AddRequest):
        try:
            job = await engine.add(req.model_dump())
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"id": job.id, "status": job.status}

    @app.get("/v1/downloads")
    async def list_downloads(status: str | None = None, queue: str | None = None):
        items = [j for j in engine.jobs.values()
                 if (status is None or j.status == status) and (queue is None or j.queue_name == queue)]
        return [_public(j) for j in sorted(items, key=lambda j: -j.created_at)]

    @app.post("/v1/downloads/{job_id}/pause")
    async def pause(job_id: str):
        await engine.pause(_exists(engine, job_id)); return {"ok": True}

    @app.post("/v1/downloads/{job_id}/resume")
    async def resume(job_id: str):
        await engine.resume(_exists(engine, job_id)); return {"ok": True}

    @app.post("/v1/downloads/{job_id}/cancel")
    async def cancel(job_id: str):
        await engine.cancel(_exists(engine, job_id)); return {"ok": True}

    class UrlBody(BaseModel):
        url: str

    @app.put("/v1/downloads/{job_id}/url")
    async def refresh(job_id: str, body: UrlBody):
        await engine.refresh_url(_exists(engine, job_id), body.url); return {"ok": True}

    @app.websocket("/v1/events")
    async def events(ws: WebSocket):
        # Browsers always send Origin on WebSocket handshakes; reject anything cross-site.
        if ws.headers.get("origin") or ws.headers.get("host", "") not in allowed_hosts:
            await ws.close(code=4403); return
        await ws.accept()
        try:
            first = await asyncio.wait_for(ws.receive_json(), timeout=5)
            if not secrets.compare_digest(str(first.get("auth", "")), token):
                await ws.close(code=4401); return
        except Exception:
            await ws.close(code=4401); return
        q = engine.bus.subscribe()
        try:
            while True:
                await ws.send_json(await q.get())
        except WebSocketDisconnect:
            pass
        finally:
            engine.bus.unsubscribe(q)

    return app


def _exists(engine, job_id: str) -> str:
    if job_id not in engine.jobs:
        raise HTTPException(404, "no such download")
    return job_id


def _public(j) -> dict:
    return {"id": j.id, "url": _redact(j.url), "filename": j.filename, "status": j.status,
            "total": j.total_size, "done": j.bytes_downloaded, "queue": j.queue_name,
            "category": j.category, "error": j.error_message, "code": j.error_code}


def _redact(url: str) -> str:
    """Hide query strings (signed-URL secrets) in list views."""
    p = urlsplit(url)
    return p._replace(query="…" if p.query else "").geturl()
```

Startup sketch:

```python
# mydm/main.py
async def serve():
    token, port = secrets.token_urlsafe(32), pick_free_port()
    write_private_json(user_dir / "api.json", {"port": port, "token": token, "pid": os.getpid()})  # mode 0600
    engine = Engine(load_config(), Store(user_dir / "mydm.db")); await engine.start()
    config = uvicorn.Config(create_app(engine, token, port), host="127.0.0.1", port=port, log_level="warning")
    await uvicorn.Server(config).serve()
```

### 4.7 Browser Extension & Native Messaging Host

#### 4.7.1 Native messaging host (`native_host/host.py`)

```python
#!/usr/bin/env python3
# Reads length-prefixed JSON from the browser and forwards it to the local engine API.
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

if os.name == "nt":                         # stdio must be binary or CRLF translation corrupts framing
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

STATE = Path(os.environ.get("PYDM_HOME", Path.home() / ".mydm")) / "api.json"
MAX_TO_BROWSER = 1024 * 1024                # browser rejects host->browser messages > 1 MiB


def read_message():
    raw = sys.stdin.buffer.read(4)
    if len(raw) < 4:
        return None                         # browser closed the pipe: exit
    (length,) = struct.unpack("=I", raw)    # native byte order
    return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))


def send_message(obj) -> None:
    data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_TO_BROWSER:
        data = json.dumps({"ok": False, "error": "response too large"}).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()               # NEVER print() to stdout: it would corrupt the stream


def engine_info():
    for attempt in range(2):
        try:
            info = json.loads(STATE.read_text())
            os.kill(info["pid"], 0)         # raises if the process is gone
            return info
        except Exception:
            if attempt == 0:
                subprocess.Popen([sys.executable, "-m", "mydm", "serve"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=0x00000008 if os.name == "nt" else 0)   # DETACHED_PROCESS
                time.sleep(2.0)
    raise RuntimeError("engine not running")


def post(path: str, payload: dict) -> dict:
    info = engine_info()
    req = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}{path}", data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {info['token']}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def handle(msg: dict) -> dict:
    kind = msg.get("type")
    if kind == "ping":
        return {"ok": True}
    if kind == "add":
        url = str(msg.get("url", ""))
        if urlsplit(url).scheme.lower() not in {"http", "https", "ftp", "ftps"}:
            return {"ok": False, "error": "unsupported scheme"}
        body = {k: msg[k] for k in ("url", "headers", "cookies", "filename_hint", "referrer", "queue") if k in msg}
        return {"ok": True, **post("/v1/downloads", body)}
    return {"ok": False, "error": f"unknown message type {kind!r}"}


def main() -> None:
    while True:
        msg = read_message()
        if msg is None:
            return
        try:
            send_message(handle(msg))
        except Exception as e:              # report, never crash silently
            send_message({"ok": False, "error": str(e)})


if __name__ == "__main__":
    main()
```

Notes: validate and size-limit every field again in the engine (the host is a convenience, not a trust boundary); do not log message contents (they contain cookies).

#### 4.7.2 Host registration manifests

**Chromium** (`com.mydm.host.json`):

```json
{
  "name": "com.mydm.host",
  "description": "MyDM native messaging host",
  "path": "C:\\Program Files\\MyDM\\mydm-host.exe",
  "type": "stdio",
  "allowed_origins": ["chrome-extension://<YOUR_EXTENSION_ID>/"]
}
```

**Firefox** (same file shape, different allow-list key):

```json
{
  "name": "com.mydm.host",
  "description": "MyDM native messaging host",
  "path": "/usr/local/bin/mydm-host",
  "type": "stdio",
  "allowed_extensions": ["mydm@example.com"]
}
```

| OS | Where the manifest is registered |
| :--- | :--- |
| **Windows** | Registry default value of `HKCU\Software\Google\Chrome\NativeMessagingHosts\com.mydm.host` (Edge: `...\Microsoft\Edge\NativeMessagingHosts\...`, Firefox: `...\Mozilla\NativeMessagingHosts\...`) pointing at the manifest file path |
| **macOS** | `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/` (Firefox: `~/Library/Application Support/Mozilla/NativeMessagingHosts/`) |
| **Linux** | `~/.config/google-chrome/NativeMessagingHosts/`, `~/.config/chromium/NativeMessagingHosts/`, `~/.config/microsoft-edge/NativeMessagingHosts/`, Firefox: `~/.mozilla/native-messaging-hosts/` |

`path` must be absolute. On Windows a Python script cannot be the host directly; ship a frozen `.exe` (PyInstaller) or a `.bat` wrapper. Confirm current paths against each browser's documentation when packaging.

#### 4.7.3 Extension (Manifest V3)

```json
{
  "manifest_version": 3,
  "name": "MyDM Integration",
  "version": "0.1.0",
  "permissions": ["downloads", "nativeMessaging", "cookies", "webRequest", "contextMenus", "storage", "tabs"],
  "host_permissions": ["<all_urls>"],
  "background": { "service_worker": "background.js" },
  "action": { "default_popup": "popup.html", "default_title": "MyDM" }
}
```

Firefox needs `browser_specific_settings.gecko.id` (matching `allowed_extensions`) and, depending on version, `background.scripts` instead of a service worker. Use the `webextension-polyfill` or feature-detect `browser` vs `chrome`.

```javascript
// background.js (Chromium MV3)
const HOST = "com.mydm.host";
const MIN_BYTES = 256 * 1024;
const state = { enabled: true, bypassUntil: 0 };
chrome.storage.local.get(["enabled"]).then(v => { if (v.enabled === false) state.enabled = false; });

const send = (msg) => chrome.runtime.sendNativeMessage(HOST, msg);

chrome.downloads.onCreated.addListener(async (item) => {
  try {
    const url = item.finalUrl || item.url;
    if (!state.enabled || Date.now() < state.bypassUntil) return;
    if (!/^(https?|ftp):/i.test(url)) return;            // leave blob:, data:, file: to the browser
    if (item.byExtensionId) return;                        // don't hijack other extensions' downloads
    if (item.fileSize > 0 && item.fileSize < MIN_BYTES) return;

    const cookies = await chrome.cookies.getAll({ url });
    const res = await send({
      type: "add",
      url,
      referrer: item.referrer || "",
      filename_hint: (item.filename || "").split(/[\\/]/).pop() || null,
      headers: { "User-Agent": navigator.userAgent, ...(item.referrer ? { Referer: item.referrer } : {}) },
      cookies: cookies.map(c => ({ name: c.name, value: c.value, domain: c.domain, path: c.path,
                                   secure: c.secure, expires: c.expirationDate ?? null }))
    });
    if (res && res.ok) {                                   // only take over if the manager accepted it
      await chrome.downloads.cancel(item.id);
      await chrome.downloads.erase({ id: item.id });
    }
  } catch (e) {
    console.warn("MyDM handoff failed; leaving download to the browser", e);   // fail open
  }
});

// Context menu: "Download with MyDM"
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({ id: "mydm-link", title: "Download with MyDM", contexts: ["link", "video", "audio"] });
});
chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const url = info.linkUrl || info.srcUrl;
  if (!url) return;
  const cookies = await chrome.cookies.getAll({ url });
  await send({ type: "add", url, referrer: tab?.url || "", headers: { "User-Agent": navigator.userAgent },
               cookies: cookies.map(({ name, value, domain, path }) => ({ name, value, domain, path })) });
});

// Media sniffing (observe only): remember manifests per tab and show a badge
const media = new Map();                                  // tabId -> [{url, kind}]
chrome.webRequest.onHeadersReceived.addListener((d) => {
  if (d.tabId < 0) return;
  const ct = (d.responseHeaders.find(h => h.name.toLowerCase() === "content-type")?.value || "").toLowerCase();
  const isHls = /\.m3u8(\?|$)/i.test(d.url) || ct.includes("mpegurl");
  const isDash = /\.mpd(\?|$)/i.test(d.url) || ct.includes("dash+xml");
  if (!isHls && !isDash) return;
  const list = media.get(d.tabId) || [];
  if (!list.some(m => m.url === d.url)) list.push({ url: d.url, kind: isHls ? "hls" : "dash" });
  media.set(d.tabId, list);
  chrome.action.setBadgeText({ tabId: d.tabId, text: String(list.length) });
}, { urls: ["<all_urls>"] }, ["responseHeaders"]);
chrome.tabs.onRemoved.addListener((id) => media.delete(id));
```

Behavioral requirements for the extension:

* **Fail open.** If the native host or engine is unreachable, do nothing and let the browser download normally. Never lose a user's download.
* **Cancel only after the manager accepted the job.** (A short overlap where both download is better than losing it.)
* **Bypass:** provide a popup toggle, a context-menu "Download with browser", and optionally a modifier key (a content script can report `Alt` key state to the background worker, because the `downloads` API does not expose modifiers).
* **POST/auth downloads:** a plain URL cannot replay a form POST. Detect `item.method` where available and leave non-GET downloads to the browser, or pass the browser's session cookies for authenticated GETs.
* **Privacy:** only collect cookies for the URL being handed off, never bulk-read cookies.

### 4.8 Command-Line Interface (`cli.py`)

```python
# mydm/cli.py
import json, os, sys
from pathlib import Path
import httpx, typer

app = typer.Typer(help="MyDM command line")

def _client() -> tuple[httpx.Client, dict]:
    info = json.loads((Path(os.environ.get("PYDM_HOME", Path.home() / ".mydm")) / "api.json").read_text())
    return httpx.Client(base_url=f"http://127.0.0.1:{info['port']}",
                        headers={"Authorization": f"Bearer {info['token']}"}, timeout=10), info

@app.command()
def add(url: str, out: str = typer.Option(None, "--out", "-o"), connections: int = 8,
        queue: str = "Main", dest: str = typer.Option(None, "--dir")):
    c, _ = _client()
    r = c.post("/v1/downloads", json={"url": url, "filename": out, "connections": connections,
                                      "queue": queue, "dest_dir": dest})
    typer.echo(r.json())

@app.command("list")
def list_(status: str = None):
    c, _ = _client()
    for j in c.get("/v1/downloads", params={"status": status}).json():
        pct = f"{100*j['done']/j['total']:.0f}%" if j["total"] else "?"
        typer.echo(f"{j['id'][:8]}  {j['status']:<12} {pct:>4}  {j['filename'] or j['url']}")

for _name in ("pause", "resume", "cancel"):
    def _mk(name):
        @app.command(name)
        def _cmd(job_id: str):
            c, _ = _client(); typer.echo(c.post(f"/v1/downloads/{job_id}/{name}").json())
    _mk(_name)

@app.command()
def refresh(job_id: str, url: str):
    c, _ = _client(); typer.echo(c.put(f"/v1/downloads/{job_id}/url", json={"url": url}).json())

if __name__ == "__main__":
    app()
```

Also useful: `mydm serve`, `mydm watch` (tail the WebSocket and render a Rich progress table), `mydm import list.txt`, `mydm export`, `mydm doctor` (checks ffmpeg, disk space, native-host registration, API reachability).

### 4.9 HLS and DASH Media Downloads

**Scope reminder:** only unencrypted streams and plain `AES-128` HLS where the key is openly served. Do not attempt to bypass DRM (Section 0.2).

```python
# mydm/media/hls.py
from __future__ import annotations

import asyncio
import os
import re
import shutil
from urllib.parse import urljoin

import httpx
import m3u8                                  # pip install m3u8
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def pick_variant(master: m3u8.M3U8, max_height: int | None = None):
    best = None
    for pl in master.playlists:
        si = pl.stream_info
        h = si.resolution[1] if si.resolution else 0
        if max_height and h > max_height:
            continue
        if best is None or (si.bandwidth or 0) > (best.stream_info.bandwidth or 0):
            best = pl
    return best or (master.playlists[0] if master.playlists else None)


def _iv_for(key, media_sequence: int) -> bytes:
    if key.iv:                                           # e.g. "0x00000000000000000000000000000001"
        return bytes.fromhex(key.iv.removeprefix("0x").removeprefix("0X").zfill(32))
    return media_sequence.to_bytes(16, "big")            # HLS default: segment sequence number


def decrypt_aes128(data: bytes, key: bytes, iv: bytes) -> bytes:
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = dec.update(data) + dec.finalize()
    unp = padding.PKCS7(128).unpadder()                  # each segment is padded independently
    return unp.update(plain) + unp.finalize()


async def _get(client: httpx.AsyncClient, url: str, headers: dict, retries: int = 5) -> bytes:
    for attempt in range(1, retries + 1):
        try:
            r = await client.get(url, headers=headers)
            r.raise_for_status()
            return r.content
        except (httpx.TransportError, httpx.HTTPStatusError):
            if attempt == retries:
                raise
            await asyncio.sleep(min(2 ** attempt, 20))


async def download_hls(client: httpx.AsyncClient, manifest_url: str, out_path: str,
                       headers: dict, concurrency: int = 8, max_height: int | None = None) -> None:
    text = (await _get(client, manifest_url, headers)).decode("utf-8", "replace")
    pl = m3u8.loads(text, uri=manifest_url)
    if pl.is_variant:                                    # master playlist -> choose a rendition
        variant = pick_variant(pl, max_height)
        manifest_url = variant.absolute_uri
        pl = m3u8.loads((await _get(client, manifest_url, headers)).decode("utf-8", "replace"), uri=manifest_url)

    for seg in pl.segments:                              # refuse DRM we do not support
        if seg.key and seg.key.method not in (None, "NONE", "AES-128"):
            raise RuntimeError(f"unsupported/protected stream (EXT-X-KEY METHOD={seg.key.method})")

    key_cache: dict[str, bytes] = {}
    sem = asyncio.Semaphore(concurrency)
    results: dict[int, bytes] = {}

    async def fetch(i: int, seg) -> None:
        async with sem:
            data = await _get(client, seg.absolute_uri, headers)
            if seg.key and seg.key.method == "AES-128":
                ku = seg.key.absolute_uri
                if ku not in key_cache:
                    key_cache[ku] = await _get(client, ku, headers)
                data = decrypt_aes128(data, key_cache[ku], _iv_for(seg.key, (pl.media_sequence or 0) + i))
            results[i] = data

    init = b""
    if pl.segments and pl.segments[0].init_section:      # fMP4 initialization segment
        init = await _get(client, pl.segments[0].init_section.absolute_uri, headers)

    await asyncio.gather(*(fetch(i, s) for i, s in enumerate(pl.segments)))

    tmp = out_path + ".raw"
    with open(tmp, "wb") as f:                           # write strictly in playlist order
        f.write(init)
        for i in range(len(pl.segments)):
            f.write(results.pop(i))                      # free memory as we go

    await remux(tmp, out_path)
    os.remove(tmp)


async def remux(src: str, dst: str) -> None:
    if not shutil.which("ffmpeg"):
        os.replace(src, dst)                             # keep the raw concatenation if no ffmpeg
        return
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-loglevel", "error", "-i", src, "-c", "copy", dst,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace')[:500]}")
```

Production improvements: stream segments to a temp directory instead of memory (long streams are large); checkpoint completed segment indices in SQLite so an interrupted HLS job resumes; apply the rate limiter and retry policy shared with the HTTP engine; handle `EXT-X-BYTERANGE`, discontinuities, live playlists (re-poll until `#EXT-X-ENDLIST`), and separate audio renditions (`EXT-X-MEDIA`) by downloading and muxing them.

**DASH outline** (`media/dash.py`):

1. Download the MPD; parse with `xml.etree.ElementTree` (watch namespaces) and reject any `ContentProtection` element that is not clear-key-free.
2. Choose one video `Representation` (by `bandwidth`/`height`) and one audio `Representation` per language.
3. Build each segment URL list:
   * `SegmentTemplate` with `$Number$` → `startNumber … startNumber + count - 1` (count from `duration`, `timescale`, and `mediaPresentationDuration`).
   * `SegmentTemplate` with `SegmentTimeline` → iterate `S@t`, `S@d`, `S@r` (repeat count) accumulating time; substitute `$Time$`.
   * `SegmentBase` / `SegmentList` → byte ranges or explicit URLs.
   * Substitute `$RepresentationID$` and `$Bandwidth$`; resolve against `BaseURL` (MPD → Period → AdaptationSet → Representation).
4. Download init segment + media segments concurrently (same worker/retry code as HLS).
5. Concatenate per track, then mux: `ffmpeg -i video.mp4 -i audio.m4a -c copy out.mp4`.

### 4.10 Site Grabber (Spider) Design

```python
# mydm/grabber.py
from __future__ import annotations

import asyncio
import fnmatch
import re
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from selectolax.parser import HTMLParser          # pip install selectolax


@dataclass
class CrawlSpec:
    start_url: str
    max_depth: int = 2
    same_host_only: bool = True
    include_subdomains: bool = False
    follow_patterns: list[str] = field(default_factory=lambda: ["*"])      # fnmatch on URL
    exclude_patterns: list[str] = field(default_factory=list)
    file_extensions: set[str] = field(default_factory=lambda: {"pdf", "zip", "mp4", "jpg", "png"})
    min_size: int | None = None
    max_pages: int = 500
    per_host_delay: float = 0.5                  # politeness
    respect_robots: bool = True
    user_agent: str = "MyDM-Spider/0.1"


def normalize(url: str) -> str:
    url, _ = urldefrag(url)
    p = urlsplit(url)
    return p._replace(netloc=p.netloc.lower(), path=p.path or "/").geturl()


class Spider:
    def __init__(self, client: httpx.AsyncClient, spec: CrawlSpec, on_file):
        self.c, self.spec, self.on_file = client, spec, on_file       # on_file(url, referer) -> queue a download
        self.seen: set[str] = set()
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last: dict[str, float] = {}

    async def _allowed(self, url: str) -> bool:
        if not self.spec.respect_robots:
            return True
        p = urlsplit(url); origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._robots:
            rp = RobotFileParser()
            try:
                r = await self.c.get(origin + "/robots.txt", timeout=10)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except httpx.HTTPError:
                rp = None
            self._robots[origin] = rp
        rp = self._robots[origin]
        return True if rp is None else rp.can_fetch(self.spec.user_agent, url)

    def _in_scope(self, url: str) -> bool:
        s = self.spec
        host, start = urlsplit(url).hostname or "", urlsplit(s.start_url).hostname or ""
        if s.same_host_only and host != start and not (s.include_subdomains and host.endswith("." + start)):
            return False
        if any(fnmatch.fnmatch(url, p) for p in s.exclude_patterns):
            return False
        return any(fnmatch.fnmatch(url, p) for p in s.follow_patterns)

    async def run(self) -> None:
        q = deque([(normalize(self.spec.start_url), 0, None)])
        pages = 0
        while q and pages < self.spec.max_pages:
            url, depth, ref = q.popleft()
            if url in self.seen or not await self._allowed(url):
                continue
            self.seen.add(url)
            ext = url.split("?")[0].rsplit(".", 1)[-1].lower() if "." in url.split("/")[-1] else ""
            if ext in self.spec.file_extensions:
                await self.on_file(url, ref); continue               # a file: hand to the engine
            await self._polite(url)
            try:
                r = await self.c.get(url, headers={"User-Agent": self.spec.user_agent})
            except httpx.HTTPError:
                continue
            if "html" not in r.headers.get("content-type", ""):
                continue
            pages += 1
            if depth >= self.spec.max_depth:
                continue
            for node in HTMLParser(r.text).css("a[href], img[src], source[src], video[src], link[href]"):
                href = node.attributes.get("href") or node.attributes.get("src")
                if not href or href.startswith(("javascript:", "mailto:", "data:", "#")):
                    continue
                nxt = normalize(urljoin(str(r.url), href))
                if nxt not in self.seen and self._in_scope(nxt):
                    q.append((nxt, depth + 1, url))

    async def _polite(self, url: str) -> None:
        host = urlsplit(url).netloc
        wait = self._last.get(host, 0) + self.spec.per_host_delay - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last[host] = time.monotonic()
```

Spider features to add: periodic re-sync using conditional requests (`If-None-Match` / `If-Modified-Since`) and a persisted "already downloaded" set; size filtering via a `HEAD`; regex filters; JavaScript-rendered pages are out of scope for a plain HTTP spider (would need a headless browser).

### 4.11 FTP / FTPS / SFTP Backends

* **FTP resume and segmentation:** each segment uses its own control+data connection and `REST <offset>` followed by `RETR`. The standard library supports this directly:

```python
# mydm/ftp.py (threaded; run each call in asyncio.to_thread)
from ftplib import FTP_TLS

class _Done(Exception): ...

def fetch_range(host, user, pw, remote_path, start, end, write_at, tls=True):
    ftp = FTP_TLS(host, timeout=30)
    ftp.login(user, pw); ftp.prot_p()
    ftp.voidcmd("TYPE I")                                  # binary
    pos = start
    def cb(block: bytes):
        nonlocal pos
        take = block[: end - pos + 1]
        write_at(pos, take); pos += len(take)
        if pos > end:
            raise _Done                                    # we have our slice
    try:
        ftp.retrbinary(f"RETR {remote_path}", cb, rest=start)
    except _Done:
        pass
    finally:
        try: ftp.close()                                   # abort by dropping the connection
        except Exception: pass
```

* **Size discovery:** `ftp.size(path)` (the `SIZE` command; requires binary mode). **Connection caps:** many FTP servers allow only 2-5 connections per IP; default to 2-4.
* **SFTP:** use `asyncssh` (`sftp.open(path).read(size, offset)` for random-access reads) or `paramiko`; one SSH connection can carry multiple concurrent reads.
* **Credentials:** never put passwords in URLs stored in the database; use `job_secrets`.

### 4.12 Step-by-Step Build Plan

#### Phase 1: Single-Stream Engine, Filename Resolver & SQLite State
1. **HTTP Client & Header Forwarding:** Build a session/client wrapper that follows redirects, applies custom headers (`User-Agent`, `Referer`, `Cookie`, `Authorization`), configures timeouts, and surfaces the final response URL and headers.
2. **Filename Resolution Module:**
   * Parse `Content-Disposition` using regex/header parsing that extracts `filename*` (decoding `charset'lang'encoded`) before `filename` (unquoting and unescaping).
   * Fall back to the basename of the redirected URL path, then the original URL path, then a fallback name plus `mimetypes.guess_extension(content_type.split(";")[0].strip())`.
   * Run path-traversal stripping, character sanitization, Windows reserved-name checks, and duplicate-file numbering (`name (1).ext`).
3. **Resumable Single-Stream Mode:** Save chunks to `temp_path` and persist `bytes_downloaded` in SQLite so pausing and restarting resumes cleanly via `Range: bytes=<offset>-` when supported.

#### Phase 2: Dynamic Multi-Connection Segmentation
1. **Range Probe:** Check `Accept-Ranges` and `Content-Length`. If `Accept-Ranges: bytes` is absent or unclear, test a `Range: bytes=0-0` request and confirm HTTP `206` plus a valid `Content-Range` header before enabling multi-connection mode.
2. **Segment Allocation & Midpoint Splitting:**
   * Create initial segments across `min(max_connections, optimal_initial_chunks)` slices.
   * Periodically (and whenever a worker finishes its assigned segment), inspect remaining bytes across all `pending` and `active` segments.
   * If `active_workers < max_connections` and the largest remaining un-downloaded span exceeds `MIN_SPLIT_BYTES` (e.g., `1024 * 1024` = 1 MB), split that span at its midpoint: shrink the existing segment's `end_byte` to `mid` and insert a new segment `[mid + 1, old_end]`, then spawn a worker for the new segment.
3. **Safe Disk Writes & Atomic Finalization:**
   * Pre-allocate or seek to `current_byte` when writing blocks so parallel segments never collide.
   * On completion of all segments, verify `bytes_downloaded == total_size` (and optional checksum), close handles, and atomically move/rename `temp_path` to `<dest_dir>/<final_filename>`.

#### Phase 3: Queues, Bandwidth Throttling & Scheduler
1. **Rate Limiter:** Implement an async/thread-safe **token-bucket limiter** shared across workers for global speed limits, plus per-job/per-queue caps and hourly/daily quota tracking.
2. **Queue Manager & Scheduler:** Run a background scheduler loop that starts queued jobs up to each queue's concurrency limit, respects scheduled start/stop windows and periodic sync intervals, and triggers post-queue actions (e.g., platform-specific sleep/shutdown commands after confirmation/grace delay).

#### Phase 4: Browser Extension, Native Messaging & Media Streams
1. **Native Messaging Host:** Implement a small Python script reading 4-byte length-prefixed JSON messages from `sys.stdin.buffer` and writing responses to `sys.stdout.buffer` (native byte order, which is little-endian on common platforms), forwarding intercepted download URLs, cookies, referrers, and user agents to the local Python engine API.
2. **Category Rules:** Match completed filenames/URLs against ordered rules (extensions, MIME types, domain patterns, size thresholds) to route files into target folders.
3. **HLS / DASH / Media Support (Optional):** Parse `.m3u8` / `.mpd` manifests, fetch segments concurrently with retry handling, decrypt if needed, and invoke `ffmpeg` to remux into `.mp4` / `.mkv` / `.mp3`.

> **Implementation note on the split step in Phase 2:** the original sketch shrinks `end_byte` to `mid` and starts the new segment at `mid + 1`. The reference code in 4.5.2 achieves the same effect with `victim.end = mid - 1` and `stolen = [mid, old_end]`. Both are correct as long as the two ranges are disjoint and their union equals the old range. The reference version also splits from the **claimed position** (`pos`), not from `start`, so it never reassigns bytes the original worker already has in memory.

Section 10 attaches acceptance criteria to each phase.

---

## 5. Critical Edge Cases & Failure Handling Matrix

### 5.1 Critical Edge Cases to Handle in Python
* **Server Ignores `Range` (`200 OK` instead of `206`):** If a worker requests `Range: bytes=5000-9999` and receives `200 OK`, do **not** write from byte `5000`—either treat the response as a full-file stream if starting at `0`, or fall back to single-connection mode.
* **Signed / Expiring URLs:** Cloud storage URLs (S3, GCS, CDNs) often expire mid-download and return `403 Forbidden` or `410 Gone` on resume. Allow updating the job's `url` in SQLite while keeping `segments` intact so the user can refresh a link and continue from existing byte offsets.
* **File Changed Upstream (`416 Range Not Satisfiable` or `ETag` mismatch):** Handle `416` gracefully (e.g., if `bytes_downloaded >= total_size`, finalize; if the remote file shrank or changed, prompt/restart cleanly).
* **Disk Space & Permissions:** Check `shutil.disk_usage(temp_dir)` and `shutil.disk_usage(dest_dir)` before starting large downloads, and handle locked destination files cleanly during final rename.
* **Thread/Task Cancellation & Clean Shutdown:** Ensure `SIGTERM`/`SIGINT` and user "Pause" commands cleanly cancel active HTTP streams, flush buffers, and mark interrupted segments accurately before exiting.

### 5.2 Extended Failure Matrix

Each row lists how to *detect* the condition, how the engine should *respond*, and what the user should *see*. The `code` column is the machine-readable `error_code` stored on the job.

| # | Scenario | Detection | Engine response | User-facing message / action | `code` |
| :-- | :--- | :--- | :--- | :--- | :--- |
| 1 | Server ignores `Range` | `200` to a ranged request | Fall back to single stream if segment covers the whole file; otherwise fail the segment | "Server doesn't support resuming; downloading in one connection" | `RANGE_IGNORED` |
| 2 | Server returns short range (clamps response) | `Content-Range` end < requested end, or body ends early | Treat as retryable; next request starts at the new watermark | none (silent) | `SHORT_BODY` |
| 3 | Misaligned `Content-Range` start | Start != requested start | Abort request; retry once; then fail | "Server sent unexpected data" | `PROTOCOL` |
| 4 | `Content-Length` lies (body longer than declared) | Bytes received exceed segment end | Truncate at `end`, cancel stream | none | n/a |
| 5 | `Content-Length` lies (shorter) | EOF before range complete | `ShortBody` retry; after repeated no-progress failures fail | "Connection closed early" | `SHORT_BODY` |
| 6 | Total size unknown (chunked/live) | No `Content-Length`, no `Content-Range` total | Single sequential stream, no resume | "Size unknown; resume not available" | n/a |
| 7 | Signed URL expired | `403`/`410` mid-job | Re-resolve from original URL once; else `needs_refresh` | "Link expired. Paste a fresh link to continue" | `NEEDS_REFRESH` |
| 8 | File changed while paused | Size/strong ETag/Last-Modified mismatch | Stop; keep partial; ask | "File changed on the server. Restart or cancel?" | `FILE_CHANGED` |
| 9 | CDN edge ETag variance | Weak/different ETag, same size & Last-Modified | Continue (log a warning), verify with hash if available | none | n/a |
| 10 | `416` on resume | Status `416` | If watermark >= total, finalize; else `FILE_CHANGED` | as above | `RANGE_416` |
| 11 | `401` | Status | Prompt for credentials; store in `job_secrets` | "Login required" | `AUTH_REQUIRED` |
| 12 | `407` | Status | Prompt for proxy credentials | "Proxy login required" | `AUTH_REQUIRED` |
| 13 | `404` | Status | Fail permanently | "File not found" | `HTTP_FATAL` |
| 14 | `429` / `503` + `Retry-After` | Status/header | Backoff honoring the header; lower connection cap for host | "Server is rate limiting; retrying in N s" | `HTTP_RETRYABLE` |
| 15 | `5xx` transient | Status | Exponential backoff with jitter | none until retries exhausted | `HTTP_RETRYABLE` |
| 16 | Redirect loop / too many redirects | `httpx.TooManyRedirects` | Fail | "Too many redirects" | `PROTOCOL` |
| 17 | Redirect to unsupported scheme (`file:`) | Scheme check | Refuse | "Blocked unsafe redirect" | `PROTOCOL` |
| 18 | TLS error (expired/self-signed/hostname) | `httpx.ConnectError` with SSL cause | Fail with details; never auto-bypass | "Certificate problem" (offer per-job override) | `TLS_ERROR` |
| 19 | DNS failure | `ConnectError` (name resolution) | Retry with backoff (network may be down) | "Can't resolve host" | `NETWORK` |
| 20 | Network down / sleep-resume | Timeouts, resets | Pause-and-wait for connectivity; resume automatically | "Waiting for network" | `NETWORK` |
| 21 | Read stall (no bytes) | `ReadTimeout` or throughput floor | Abort request; retry on a fresh connection | none | n/a |
| 22 | Disk full mid-download | `OSError` (`ENOSPC`) on write | Pause the job, keep state, notify | "Disk full: free space and resume" | `DISK_SPACE` |
| 23 | Insufficient space at start | Preflight | Refuse to start | "Need X GB free" | `DISK_SPACE` |
| 24 | Destination not writable / path too long | `PermissionError`, `OSError` | Fail before download | "Can't write to folder" | `PERMISSION` |
| 25 | `.part` file deleted externally | Missing on resume | Restart from zero (or ask) | "Partial file was removed" | `FILE_CHANGED` |
| 26 | `.part` file truncated/modified externally | Size mismatch on resume | Restart | same | `FILE_CHANGED` |
| 27 | Antivirus locks or deletes the temp file | `PermissionError` | Retry briefly; then fail with hint | "Security software blocked the file" | `PERMISSION` |
| 28 | Final rename fails (locked/exists) | `OSError` | Retry with backoff; fall back to unique name | "Couldn't finalize; saved as X" | `PERMISSION` |
| 29 | Filename collision with in-flight job | DB unique index | Reserve unique name at creation | n/a | n/a |
| 30 | Crash during checkpoint | Startup reconciliation | Reset `active`→`pending`, `pos=written` | Job appears paused | n/a |
| 31 | Power loss with unflushed data | Watermark <= durable data (1.4.2) | Re-download a few seconds of data | none | n/a |
| 32 | Two instances of the app | Lock file | Second instance forwards its request to the first | n/a | n/a |
| 33 | Clock change / DST during schedule | Use monotonic for durations, wall clock for windows | Evaluate windows with timezone-aware datetimes | n/a | n/a |
| 34 | System sleep during download | Timeouts on wake | Treated as network failure: retry | none | n/a |
| 35 | Server limits connections per IP | Burst of `429`/resets after ramp-up | Retire workers; remember per-host cap | none | n/a |
| 36 | Content-Encoding: gzip on a range response | Header present | Always send `Accept-Encoding: identity`; read raw bytes | none | n/a |
| 37 | HTML error page returned as a "file" (`200`, `text/html`) | Content-Type mismatch vs extension; small size | Warn before saving | "Server returned a web page, not a file" | `UNEXPECTED_HTML` |
| 38 | Zero-byte resource | `Content-Length: 0` / probe `416` | Create empty file | none | n/a |
| 39 | Hash mismatch | Post-verify | Keep file under a `.corrupt` name; offer retry | "File failed integrity check" | `HASH_MISMATCH` |
| 40 | Header injection in user-supplied headers | CR/LF in values | Reject at API validation | "Invalid header" | `VALIDATION` |
| 41 | Huge `Content-Length` (absurd size) | Compare with free space and a configurable max | Refuse | "File larger than free space" | `DISK_SPACE` |
| 42 | URL with credentials (`user:pass@host`) | URL parse | Strip from stored URL; move to `job_secrets` | n/a | n/a |
| 43 | IDN / punycode hosts | `urlsplit` + `idna` | Normalize; display Unicode, request punycode | n/a | n/a |
| 44 | Server sends different content per `User-Agent` | Mismatch between probe and segments | Use the identical header set for every request in a job | n/a | n/a |
| 45 | HTTP→HTTPS or host change on redirect during resume | `effective_url` changes | Re-validate total/validators | none | n/a |

### 5.3 Error Classification Rules of Thumb

* **Retryable (automatic):** network errors, timeouts, `408/425/429/500/502/503/504`, short bodies. Retry with exponential backoff + jitter, resetting the counter on progress.
* **Needs user input:** `401/407`, `403/410` after one re-resolve, file changed, TLS problems, disk full.
* **Fatal:** `404`, unsupported scheme, protocol violations that persist, permission errors.
* **Never auto-retry forever.** Cap total retries per segment *without progress* and surface the last error.

---

## 6. Testing Strategy

A download manager is a distributed system in miniature (network, disk, process crashes). Its worst bugs are silent corruption and non-resumable jobs. Test accordingly.

### 6.1 Test Pyramid

| Layer | What | Tools | Examples |
| :--- | :--- | :--- | :--- |
| **Unit** | Pure logic | `pytest` | Filename resolver table (3.5), `parse_retry_after`, `in_window`, category routing, Content-Range parsing |
| **Property-based** | Invariants under random operation sequences | `hypothesis` | Segment map never overlaps or loses bytes (6.3) |
| **Component** | Engine against a local fault-injecting server | `pytest-asyncio` + test server (6.2) | Resume after kill, 200-instead-of-206, ETag change |
| **End-to-end** | Real browser + extension + host + engine | Playwright (Chromium) with the extension loaded | "click a download link → job appears → file saved → hash matches" |
| **Crash/chaos** | Kill -9 mid-download, power-loss simulation | Subprocess + signals, `os._exit` | Resume yields byte-identical file |
| **Performance** | Throughput and CPU | Local server + `py-spy` | Section 8.5 |
| **Cross-platform** | Windows/macOS/Linux | CI matrix | Reserved names, long paths, MOTW |

### 6.2 Fault-Injecting Test Server

A tiny range-capable server whose behavior is switchable per path. It is the single most valuable test asset.

```python
# tests/fixtures/server.py
from __future__ import annotations

import asyncio
import hashlib
import os
import re

from aiohttp import web

PAYLOAD = os.urandom(32 * 1024 * 1024)                 # deterministic per test session
SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


def make_app(*, honor_range=True, per_conn_bps=0, drop_after=None, strong_etag='"v1"',
             fail_first_n=0, status_on_resume=None, chunked_no_length=False) -> web.Application:
    state = {"requests": 0}

    async def handler(request: web.Request) -> web.StreamResponse:
        state["requests"] += 1
        if state["requests"] <= fail_first_n:
            return web.Response(status=503, headers={"Retry-After": "1"})
        if status_on_resume and "Range" in request.headers and not request.headers["Range"].startswith("bytes=0-"):
            return web.Response(status=status_on_resume)       # e.g. 403 to simulate expired links

        total, start, end, status = len(PAYLOAD), 0, len(PAYLOAD) - 1, 200
        rng = request.headers.get("Range")
        m = re.match(r"bytes=(\d*)-(\d*)$", rng or "")
        if honor_range and m:
            if m[1] == "" and m[2]:                           # suffix range: last N bytes
                start = max(0, total - int(m[2]))
            else:
                start = int(m[1] or 0)
                end = min(int(m[2]), total - 1) if m[2] else total - 1
            if start >= total:
                return web.Response(status=416, headers={"Content-Range": f"bytes */{total}"})
            status = 206

        headers = {"ETag": strong_etag, "Accept-Ranges": "bytes" if honor_range else "none",
                   "Content-Disposition": 'attachment; filename="test.bin"'}
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        if not chunked_no_length:
            headers["Content-Length"] = str(end - start + 1)

        resp = web.StreamResponse(status=status, headers=headers)
        await resp.prepare(request)
        sent, pos, block = 0, start, 64 * 1024
        while pos <= end:
            n = min(block, end - pos + 1)
            await resp.write(PAYLOAD[pos:pos + n])
            pos += n; sent += n
            if drop_after and sent >= drop_after:
                request.transport.close()                    # simulate a mid-stream reset
                return resp
            if per_conn_bps:
                await asyncio.sleep(n / per_conn_bps)        # per-CONNECTION throttle
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_route("*", "/file", handler)
    app["state"] = state
    return app
```

### 6.3 Property-Based Test for the Segment Map

```python
# tests/test_segments_property.py
from hypothesis import given, strategies as st
from mydm.segments import SegmentMap, SegStatus

@given(total=st.integers(1, 5_000_000),
       initial=st.integers(1, 8),
       min_split=st.integers(1, 200_000),
       ops=st.lists(st.tuples(st.sampled_from(["acquire", "claim", "commit", "complete"]),
                              st.integers(0, 7), st.integers(1, 300_000)), max_size=400))
def test_invariants_hold_under_any_sequence(total, initial, min_split, ops):
    m = SegmentMap.create(total, initial, min_split)
    held: dict[int, object] = {}
    for op, w, n in ops:
        if op == "acquire" and w not in held:
            s = m.acquire(f"w{w}")
            if s: held[w] = s
        elif w in held:
            s = held[w]
            if op == "claim":
                m.claim(s, n)
            elif op == "commit":
                pending = s.pos - s.written
                m.commit(s, min(n, max(0, pending)))
            elif op == "complete" and s.written > s.end:
                m.complete(s); held.pop(w)
        m.check_invariants()                          # disjoint, covering, cursors ordered

def test_split_never_steals_claimed_bytes():
    m = SegmentMap.create(100_000_000, 1, 1_000_000)
    s0 = m.acquire("a"); m.claim(s0, 10_000_000)
    s1 = m.acquire("b")                               # steals from the unclaimed part only
    assert s1.start >= s0.pos
    m.check_invariants()
```

### 6.4 Component Test Matrix

| Test | Server config | Assertion |
| :--- | :--- | :--- |
| Happy path, 8 connections | defaults | SHA-256 equals `SHA256`; N>1 connections were used |
| Per-connection throttle | `per_conn_bps=1 MB/s` | 8 connections finish ~6-8x faster than 1 |
| Server ignores Range | `honor_range=False` | Correct file via a single stream; no misaligned writes |
| Mid-stream resets | `drop_after=2 MB` | Completes; hash matches; retries recorded |
| Transient 503 | `fail_first_n=3` | Completes after backoff |
| Expired link on resume | `status_on_resume=403` | Ends `needs_refresh`; after `refresh_url`, completes without re-downloading finished bytes |
| File changed while paused | swap `strong_etag` | Ends `file_changed` |
| Pause/resume x20 | defaults | Hash matches; total bytes requested ≤ size + small overhead |
| Kill -9 at random times (20 runs) | defaults | Resume completes; hash matches |
| Chunked, no length | `chunked_no_length=True` | Completes via unknown-size path |
| Disk full | tiny tmpfs / quota | Job pauses with `DISK_SPACE`, resumes after freeing space |
| Slow consumer of events | 10k events | Engine memory bounded (bus drops oldest) |

### 6.5 Crash-Safety Test (the one that matters)

```python
# tests/test_crash_resume.py (outline)
# 1. Start the engine in a subprocess downloading the 32 MiB test file at 2 MB/s.
# 2. After a random 1-10 s, SIGKILL the subprocess (Windows: TerminateProcess).
# 3. Start a new engine on the same data directory; assert the job is 'paused'.
# 4. Resume; wait for completion.
# 5. Assert sha256(file) == SHA256 and that the server saw fewer than size*1.15 bytes requested.
# Repeat 25x with different kill times. Any hash mismatch is a release blocker.
```

### 6.6 CI & Quality Gates

* **Matrix:** Windows, macOS, Ubuntu × Python 3.11/3.12/3.13.
* **Static:** `ruff` (lint/format), `mypy --strict` on `segments`, `filenames`, `probe`, `ratelimit`.
* **Coverage targets:** ≥ 90% lines on `segments.py`, `filenames.py`, `probe.py`; ≥ 80% overall.
* **Gates:** property tests and crash-resume tests must pass on every PR; a nightly job runs 200 crash iterations.
* **Fuzzing:** fuzz `parse_content_disposition` and `CONTENT_RANGE_RE` with `hypothesis`/`atheris`; the invariant is "never raises, never returns a path component".
* **Dependency hygiene:** `pip-audit` in CI; pin with hashes in release builds.

---

## 7. Security & Privacy Threat Model

### 7.1 Assets and Trust Boundaries

| Asset | Why it matters |
| :--- | :--- |
| Browser cookies / `Authorization` headers / proxy creds | Account takeover if leaked |
| Local filesystem | A bad filename or post-action could overwrite or execute files |
| Local API & native-host channel | Control plane for everything above |
| Download history & URLs (often signed or containing tokens) | Privacy and capability URLs |
| Update channel & installer | Supply-chain compromise |

**Trust boundaries:** (1) remote servers are untrusted; (2) web pages and other local processes/users are untrusted; (3) the browser extension is semi-trusted (limited by the allow-list); (4) the engine process is trusted.

### 7.2 Threats and Mitigations

| # | Threat | Mitigation |
| :-- | :--- | :--- |
| 1 | **Malicious web page calls the local HTTP API** (CSRF, DNS rebinding) | Bind `127.0.0.1`; bearer token in a `0600` file; validate `Host`; reject any request carrying `Origin`; no CORS; WebSocket auth by first message; random high port |
| 2 | **Another local user reads the token** | Per-user data dir with owner-only permissions (`chmod 600` / Windows ACL); do not use shared temp paths |
| 3 | **Rogue extension talks to the native host** | `allowed_origins` / `allowed_extensions` allow-list; validate message schemas; rate-limit |
| 4 | **Path traversal via `Content-Disposition`/URL** | Sanitizer (3.3) + verify the final path with `Path.resolve()` is inside `dest_dir` |
| 5 | **Overwriting sensitive files** | Never overwrite by default (`unique_path`); require confirmation for overwrite; never follow symlinks in the destination (`os.path.realpath` check) |
| 6 | **Dangerous file auto-execution** | Never auto-open executables/scripts; apply Mark-of-the-Web / quarantine attribute; warn on risky extensions |
| 7 | **Credential leakage in logs/UI/exports** | Redaction filter for `Cookie`, `Authorization`, `Set-Cookie`, and query parameters named like `token`, `sig`, `signature`, `key`, `X-Amz-*`; separate `job_secrets` table; exclude secrets from exports |
| 8 | **Credentials sent to the wrong host after redirect** | Cookie jar with domain scoping; drop `Authorization` and custom auth headers on cross-origin redirects |
| 9 | **TLS downgrade / MITM** | Verify certificates by default; per-job, loudly-labeled override only; support custom CA bundle |
| 10 | **Command injection in post-actions or AV hook** | `subprocess` with list argv and `shell=False`; substitute `{path}` as one argument; never interpolate into a shell string |
| 11 | **Resource exhaustion** (absurd `Content-Length`, endless redirects, tiny segments, spider traps) | Free-space preflight; max redirects; `MIN_SPLIT_BYTES`; spider `max_pages`/`max_depth`; global connection cap |
| 12 | **Decompression bombs** | Download raw bytes (`Accept-Encoding: identity`, `aiter_raw`); never auto-extract archives |
| 13 | **SSRF when remote control is enabled** | Deny private/link-local/loopback targets (`169.254.0.0/16`, RFC1918, `::1`) for API-submitted URLs unless explicitly allowed; re-check after every redirect |
| 14 | **Header injection** | Reject CR/LF in header names/values (also enforced by `httpx`) |
| 15 | **Malicious spider content** | Don't execute JS; same-scope rules; strip dangerous schemes; cap sizes |
| 16 | **Update/supply-chain attack** | Signed releases (Authenticode / Apple notarization / GPG), signed update manifests, hash-pinned dependencies, reproducible builds where feasible |
| 17 | **Privacy of history** | Allow "private mode" (no history persisted), "clear history", and an opt-out for telemetry; telemetry (if any) is opt-in and never includes URLs |
| 18 | **Time-of-check/time-of-use on destination** | Create files with `O_EXCL` where possible; re-check just before the final move |
| 19 | **Elevated privileges** | Run unprivileged; never require admin except installer steps that need it (and keep them minimal) |
| 20 | **Extension over-privilege** | Request the minimum permissions; document why each is needed; collect cookies only for the specific URL being handed off |

### 7.3 Secure Defaults Checklist

- [ ] API bound to loopback, token required, `Host`/`Origin` enforced
- [ ] TLS verification on
- [ ] Secrets in `job_secrets` (optionally OS keyring), redacted everywhere else
- [ ] No auto-execution of downloaded files
- [ ] Filename sanitizer + resolved-path containment check
- [ ] Post-action commands run without a shell
- [ ] Spider honors `robots.txt` and rate limits by default
- [ ] DRM-protected streams refused with a clear message

---

## 8. Performance Engineering & Tuning

### 8.1 Where Time Goes

```text
network RTT & TCP ramp-up  ->  per-connection throttles  ->  TLS CPU  ->  Python per-chunk overhead
                                                                    ->  disk write latency  ->  fsync stalls
```

Python is rarely the bottleneck on a typical home connection (≤ 1 Gbit/s). It becomes relevant at multi-Gbit speeds or on weak CPUs. Measure before optimizing (8.5).

### 8.2 Tuning Knobs

| Knob | Effect | Guidance |
| :--- | :--- | :--- |
| Read chunk size (`aiter_raw`) | Per-chunk overhead vs latency | 64-256 KiB. Smaller chunks mean more Python overhead; larger chunks delay rate-limiter/pause response |
| Write buffer (`FLUSH_BYTES`) | Syscalls vs memory | 256 KiB-1 MiB per worker |
| Connections per file | Parallelism | 4-8 typical; adaptive ramp to ≤ 16; > 16 rarely helps and risks bans |
| `MIN_SPLIT_BYTES` | Splitting granularity | 4 MiB default; scale up on high-RTT links (1.2.3) |
| Checkpoint interval | Crash-loss window vs `fsync` cost | 1-5 s; lengthen on HDDs |
| Preallocation | Fragmentation vs instant start | `sparse` for SSD/NTFS/ext4; `full` for HDD to reduce fragmentation (on filesystems that support it) |
| Disk strategy on HDDs | Random-write penalty with many segments | Fewer connections, larger `MIN_SPLIT_BYTES`, larger write buffers |
| Temp dir on same volume as destination | Final move is an atomic rename | Strongly recommended |
| `uvloop` (Linux/macOS) | Faster event loop | Optional drop-in: `uvloop.install()` |
| HTTP/2 | Streams share one TCP | Disable for bulk segments |
| Socket buffers | Throughput on high-BDP links | Allow OS autotuning; avoid hard-coding `SO_RCVBUF` |
| UI event rate | Avoid flooding the UI | Throttle progress events to ~2/s per job; coalesce |
| DB writes | SQLite contention | One transaction per checkpoint; WAL; `synchronous=NORMAL` |

### 8.3 Memory Discipline

* Bound per-worker buffers (≤ 1 MiB). Total working set ≈ `connections × (read chunk + write buffer)` plus bookkeeping, which is a few MB.
* HLS/DASH: stream segments to disk, not to a dict of bytes (the reference code keeps results in memory for clarity).
* Event bus queues are bounded and drop the oldest.

### 8.4 Multi-Process Option for Extreme Throughput

If profiling shows the GIL or TLS decryption saturating a core at very high speeds:

1. Keep one asyncio process per active job (or per N jobs) and coordinate via the API; or
2. Move the hot loop (read → write) to a compiled extension (Rust with `pyo3`, or Cython), keeping Python for orchestration; or
3. Use `pycurl`/libcurl multi interface for the transport layer.

Most products never need this. Treat it as a later optimization.

### 8.5 Benchmark Plan

1. **Baseline:** `curl -o /dev/null` against the same URL; this is your ceiling.
2. **Single connection:** engine with `connections=1`; compare to the baseline (should be within ~5%).
3. **Scaling curve:** run `connections ∈ {1, 2, 4, 8, 16, 32}`; plot MB/s. Find the knee; it informs the adaptive controller defaults.
4. **Throttled server:** use the test server with `per_conn_bps` to verify near-linear scaling until the link saturates.
5. **CPU profile:** `py-spy record -o profile.svg --pid <pid>` during a sustained download; look for time in `to_thread`, SSL, and per-chunk bookkeeping.
6. **Disk matrix:** NVMe, SATA SSD, HDD, network share; vary `FLUSH_BYTES` and checkpoint interval.
7. **Regression guard:** store results per release; fail CI on a >15% throughput regression in a deterministic local benchmark.

### 8.6 Metrics to Expose

* Per job: speed (EMA), ETA, active workers, retries, bytes re-downloaded, time-to-first-byte, stall events.
* Per host: observed connection cap, `429` count.
* Engine: event-loop lag (a scheduled `sleep(0.1)` drift), DB checkpoint duration, open file handles.

---

## 9. Packaging, Distribution & Operations

### 9.1 Packaging

| Piece | Approach |
| :--- | :--- |
| **Engine + CLI** | `pyproject.toml` with console-script entry points (`mydm`, `mydm-host`); `pipx install` for developers |
| **Desktop bundle** | PyInstaller/Nuitka one-folder build (one-file builds are slower to start and trigger more AV heuristics) |
| **Native-messaging host** | A small frozen executable `mydm-host(.exe)` (fast startup matters because browsers spawn it per connection) |
| **Windows installer** | MSI/MSIX or Inno Setup: install files, write registry keys for native-messaging manifests (HKCU), optional autostart (Run key or Task Scheduler), Start Menu entries |
| **macOS** | `.app` bundle in a signed, notarized `.dmg`; install manifests under the user's `Library/Application Support/<Browser>/NativeMessagingHosts/`; LaunchAgent for autostart |
| **Linux** | `.deb`/`.rpm`, AppImage or Flatpak (note Flatpak sandboxing complicates native messaging); manifests under `~/.config/<browser>/NativeMessagingHosts/` |
| **Browser extension** | Chrome Web Store, Edge Add-ons, Firefox AMO (signing required for release Firefox) |
| **Code signing** | Windows Authenticode, Apple Developer ID + notarization, GPG-signed packages |

### 9.2 Operations

* **Data directory layout** (per user): `config.toml`, `mydm.db` (+WAL files), `api.json` (0600), `logs/`, `partials/` (if not placed beside destinations).
* **Logging:** rotating JSON logs with the redaction filter; a "Create diagnostics bundle" command that collects redacted logs, versions, and settings.
* **Migrations:** `PRAGMA user_version`-based; take a backup (`mydm.db.bak`) before migrating; test upgrade paths from every released version.
* **Auto-update:** signed manifest, staged rollout, rollback support; never update while a power action is pending or files are finalizing.
* **Crash handling:** top-level exception hook that records state and relaunches the engine; jobs resume as `paused`.
* **Uninstall:** remove registry keys/manifests/autostart; ask before deleting history and partial files.
* **Telemetry:** opt-in only, minimal (version, OS, anonymized error codes), never URLs, filenames, or cookies.
* **Localization:** externalize strings from day one (gettext or Fluent), format sizes/speeds with locale-aware helpers, support RTL layouts.
* **Accessibility:** keyboard navigation, screen-reader labels, high-contrast theme, no color-only status indicators.

---

## 10. Phased Roadmap with Acceptance Criteria

Estimates assume one experienced developer; scale accordingly.

| Phase | Deliverables | Acceptance criteria | Est. |
| :--- | :--- | :--- | :--- |
| **M0: Foundations** | Repo, CI, config, logging, test server (6.2), error taxonomy | CI green on 3 OSes; test server serves ranged/throttled/faulty responses | 3-5 d |
| **M1: Single-stream + names** (Phase 1) | HTTP client, resolver (3.3), SQLite store, pause/resume | Resolver table (3.5) passes; kill -9 then resume gives identical SHA-256 | 1-2 wk |
| **M2: Multi-connection** (Phase 2) | Probe, SegmentMap, workers, validation, atomic finalize | Property tests pass; 8-way download of throttled server ≥ 6x faster than 1-way; `200`-instead-of-`206` handled; 25x crash-resume loop passes | 2-3 wk |
| **M3: Robustness** | Retry/backoff, stall detection, refresh-URL, file-changed flow, disk preflight, failure matrix (5.2) rows 1-30 covered | Every matrix row has an automated test or a documented manual test | 1-2 wk |
| **M4: Queues & limits** (Phase 3) | Queue manager, windows, token buckets, quotas, power actions | Scheduler honors windows across midnight; limiter keeps measured speed within ±5% of the cap | 1-2 wk |
| **M5: API + CLI + minimal UI** | FastAPI app, WebSocket events, Typer CLI, simple desktop/web UI | Security checks 7.3 pass; UI shows live segment map and speeds | 2 wk |
| **M6: Browser integration** (Phase 4a) | MV3 extension, native host, registration installers, cookie/referrer capture, bypass, fail-open | Playwright E2E passes on Chromium; Firefox manual pass; host survives engine restart | 2 wk |
| **M7: Media** (Phase 4c) | HLS (AES-128), ffmpeg remux, manifest sniffing, quality picker; DASH | Test HLS/DASH fixtures produce playable files; DRM manifests are refused cleanly | 2-3 wk |
| **M8: Power features** | Adaptive connections, categories UI, hash/AV hooks, MOTW, duplicate dialog, history, batch import | Adaptive controller never reduces throughput by >5% vs best fixed setting on test profiles | 2 wk |
| **M9: Spider & protocols** | Site grabber, FTP/SFTP, Metalink | Crawl respects robots/depth/rate; FTP resume works against a local server | 2-3 wk |
| **M10: Release engineering** | Installers, signing, auto-update, docs, diagnostics bundle, i18n scaffolding | Clean install/upgrade/uninstall on 3 OSes; update rollback tested | 2 wk |

### 10.1 Definition of Done (per feature)

1. Behavior documented, including failure modes and user-visible messages.
2. Unit + component tests; property/crash tests where state is involved.
3. No new secrets in logs (redaction test).
4. Works on Windows, macOS, Linux (or explicitly documented as platform-specific).
5. Settings exposed with sane defaults and validation.
6. Metrics/logging added for the new path.

### 10.2 Risk Register

| Risk | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- |
| Silent corruption from a splitting bug | Medium | Critical | Property tests, crash-resume loop, final size + optional hash verification, conservative checkpoint ordering |
| Manifest V3 limits capture capability | Medium | High | Use `downloads` + observational `webRequest`; fail open; keep a context-menu path and clipboard monitor as fallbacks |
| Servers ban aggressive multi-connection clients | Medium | Medium | Adaptive controller, per-host caps, honor `Retry-After`, sensible defaults |
| Native-messaging install friction (registry/permissions) | Medium | Medium | Installer registers manifests; `mydm doctor` diagnoses; clear docs |
| AV false positives on frozen executables | Medium | Medium | Code signing, one-folder builds, avoid packers, submit to vendors |
| Python performance ceiling on very fast links | Low | Medium | Benchmark early (8.5); keep the transport swappable (8.4) |
| Legal/ToS exposure from media features | Medium | High | Refuse DRM, neutral language, robots.txt default, clear disclaimers |
| Scope creep (spider, media, FTP) | High | Medium | Strict phase gates; P0 features first (2.2) |

---

## Appendix A: HTTP Status & Header Handling Matrix

### A.1 Status Codes

| Status | During probe | During segment download | Action |
| :--- | :--- | :--- | :--- |
| `200` | Range ignored (or non-range server) | Valid only when the request covered the whole file | Single-stream mode or `RangeIgnored` |
| `206` | Range supported: parse `Content-Range` | Expected | Validate start, total, validators |
| `301/302/303/307/308` | Followed automatically | Followed | Record `effective_url`; cap at 20 |
| `400` | Fatal | Fatal | "Bad request" |
| `401` | `AuthRequired` | `AuthRequired` | Prompt; store credentials |
| `403` | `NeedsRefresh` (or WAF) | `NeedsRefresh` after one re-resolve | Ask for a fresh link |
| `404` | Fatal | Fatal | "Not found" |
| `405` (to `HEAD`) | Use ranged `GET` instead | n/a | Never rely on `HEAD` only |
| `407` | `AuthRequired` (proxy) | same | Prompt for proxy credentials |
| `408` | Retry | Retry | Backoff |
| `410` | `NeedsRefresh` | `NeedsRefresh` | Link gone/expired |
| `416` | Possibly an empty file | Finalize or `FileChanged` | Compare watermark to total |
| `425`, `429` | Retry with `Retry-After` | Retry; reduce connections | Backoff + per-host cap |
| `451` | Fatal | Fatal | "Unavailable for legal reasons" |
| `500/502/504` | Retry | Retry | Exponential backoff |
| `503` | Retry with `Retry-After` | Retry | Honor header |

### A.2 Headers We Send

| Header | Value | Why |
| :--- | :--- | :--- |
| `Range` | `bytes=a-b` | Segment request |
| `If-Range` | Strong ETag or `Last-Modified` | Ensure the file did not change |
| `Accept-Encoding` | `identity` | Raw bytes; stable offsets |
| `User-Agent` | Same for the whole job | Consistent content |
| `Referer` | From the browser | Hotlink protection |
| `Cookie` | From the jar (not a static string) | Session access |
| `Authorization` | Only for the original origin | Auth without leaking |
| `Connection` | default (keep-alive) | Reuse |

### A.3 Headers We Read

| Header | Use |
| :--- | :--- |
| `Content-Length` | Size on `200`; slice size on `206` |
| `Content-Range` | Authoritative total and offsets |
| `Accept-Ranges` | Hint only |
| `ETag`, `Last-Modified` | Validators |
| `Content-Disposition`, `Content-Type` | Naming |
| `Content-Encoding` | Must be absent/`identity` for stable ranges |
| `Retry-After` | Backoff |
| `Location` | Redirect handling |
| `Digest` / `Repr-Digest` / `Content-MD5` | Optional integrity |
| `Set-Cookie` | Update the jar |

---

## Appendix B: Sample Configuration File

```toml
# ~/.mydm/config.toml

[general]
default_save_dir      = "~/Downloads"
temp_dir              = ""                    # empty = <dest>/.mydm
monitored_extensions  = ["zip","rar","7z","gz","iso","exe","msi","dmg","pkg","deb","apk",
                         "pdf","epub","mp3","flac","mp4","mkv","webm","avi","mov"]
min_intercept_size    = 262144                # 256 KiB
bypass_modifier       = "alt"

[connection]
max_connections           = 8
max_connections_per_host  = 8
min_split_bytes           = 4194304           # 4 MiB
connect_timeout           = 15
read_timeout              = 45
max_retries               = 8
backoff_base              = 1.0
backoff_max               = 60
http2                     = false
adaptive                  = true
checkpoint_interval       = 2.0

[limits]
global_bps = 0                                 # 0 = unlimited

  [[limits.profiles]]                          # throttle during working hours
  days  = [0,1,2,3,4]
  start = "08:00"
  end   = "18:00"
  bps   = 2097152                              # 2 MiB/s

  [[limits.quota]]
  period = "month"
  bytes  = 536870912000                        # 500 GiB
  action = "throttle"

[[queues]]
name           = "Main"
max_concurrent = 3
on_complete    = "none"

[[queues]]
name           = "Nightly"
max_concurrent = 2
on_complete    = "shutdown"
schedule       = [{ days = [0,1,2,3,4,5,6], start = "01:00", end = "06:00" }]

[network]
user_agent  = "MyDM/0.1"
verify_tls  = true
ca_bundle   = ""

  [network.proxy]
  mode   = "system"                            # none | system | manual | pac
  url    = ""
  bypass = ["localhost","127.0.0.1","::1"]

[files]
on_conflict        = "rename"                  # rename | overwrite | skip | ask
preallocate        = "sparse"                  # none | sparse | full
mark_of_the_web    = true

[post]
verify_hash   = true
av_command    = []                             # e.g. ["clamscan","--no-summary","{path}"]
open_when_done = false

[logging]
level           = "INFO"
redact_secrets  = true

[api]
bind = "127.0.0.1"
port = 0                                       # 0 = pick a free port at startup

[[categories]]
name = "Compressed"; directory = "Compressed"; extensions = ["zip","rar","7z","gz","tar","iso"]
[[categories]]
name = "Video";      directory = "Video";      extensions = ["mp4","mkv","webm","avi","mov"]; mime_prefixes = ["video/"]
[[categories]]
name = "Programs";   directory = "Programs";   extensions = ["exe","msi","dmg","pkg","deb","apk"]
```

---

## Appendix C: Extension → MIME → Category Reference

| Category | Common extensions | Typical `Content-Type` |
| :--- | :--- | :--- |
| **Compressed / Archives** | `.zip .rar .7z .gz .tar .tar.gz .bz2 .xz .zst .iso` | `application/zip`, `application/x-rar-compressed`, `application/x-7z-compressed`, `application/gzip`, `application/x-tar` |
| **Documents** | `.pdf .doc .docx .xls .xlsx .ppt .pptx .txt .csv .epub` | `application/pdf`, `application/vnd.openxmlformats-officedocument.*`, `text/plain`, `text/csv`, `application/epub+zip` |
| **Music** | `.mp3 .flac .wav .aac .m4a .ogg .opus` | `audio/mpeg`, `audio/flac`, `audio/x-wav`, `audio/mp4`, `audio/ogg` |
| **Video** | `.mp4 .mkv .webm .avi .mov .wmv .flv .ts` | `video/mp4`, `video/webm`, `video/x-matroska`, `video/quicktime` |
| **Programs / Installers** | `.exe .msi .dmg .pkg .deb .rpm .apk .appimage` | `application/vnd.microsoft.portable-executable`, `application/x-apple-diskimage`, `application/vnd.android.package-archive`, `application/octet-stream` |
| **Images** | `.jpg .png .gif .webp .svg .bmp .tiff .heic` | `image/jpeg`, `image/png`, `image/gif`, `image/webp`, `image/svg+xml` |
| **Streaming manifests** | `.m3u8 .mpd` | `application/vnd.apple.mpegurl`, `application/x-mpegURL`, `application/dash+xml` |
| **Generic / unknown** | (none) | `application/octet-stream`, `binary/octet-stream`, `application/force-download` |

---

## Appendix D: Glossary

| Term | Meaning |
| :--- | :--- |
| **Accept-Ranges** | Response header advertising whether byte-range requests are supported |
| **BDP (bandwidth-delay product)** | Bandwidth × RTT: the amount of data needed in flight to fill a path |
| **Checkpoint** | A durable record of progress (data fsync'd, then database updated) |
| **Content-Range** | Header describing which bytes of the representation a `206` carries |
| **Dynamic segmentation** | Splitting the largest remaining byte range when a worker becomes free |
| **ETag** | Opaque validator identifying a specific version of a resource |
| **Fail open** | On error, defer to default behavior (the browser's own download) instead of blocking |
| **HLS** | HTTP Live Streaming (Apple, RFC 8216): `.m3u8` playlists plus media segments |
| **DASH** | Dynamic Adaptive Streaming over HTTP (MPEG-DASH): `.mpd` manifest plus segments |
| **Mark-of-the-Web (MOTW)** | Metadata flagging a file as downloaded from the internet (Windows `Zone.Identifier`, macOS quarantine) |
| **Native Messaging** | Browser mechanism for an extension to exchange JSON with a registered local executable |
| **Segment (chunk)** | A contiguous byte range fetched by one HTTP request |
| **Sparse file** | A file whose unwritten regions consume no disk space until written |
| **Token bucket** | Rate-limiting algorithm that permits bursts while enforcing an average rate |
| **Watermark** | Offset below which all bytes of a segment are durably written |
| **Work stealing** | An idle worker takes part of another worker's remaining workload |

---

## Appendix E: Standards & Reference Reading

* **RFC 9110**: HTTP Semantics (range requests, conditional requests, status codes, `Content-Range`, `If-Range`). Supersedes RFC 7231/7232/7233.
* **RFC 9112 / RFC 9113**: HTTP/1.1 and HTTP/2 message syntax and framing.
* **RFC 6266**: `Content-Disposition` in HTTP. **RFC 8187**: UTF-8/percent-encoded header parameter values (`filename*`), which supersedes RFC 5987.
* **RFC 2231** and **RFC 2047**: parameter continuations and encoded-words (legacy encodings seen in the wild).
* **RFC 3986**: URI syntax. **RFC 6265**: HTTP cookies.
* **RFC 7617 / RFC 7616**: HTTP Basic and Digest authentication. **RFC 4559**: SPNEGO (Negotiate/Kerberos/NTLM) over HTTP.
* **RFC 9530**: Digest Fields (`Content-Digest`, `Repr-Digest`).
* **RFC 8216**: HTTP Live Streaming. **ISO/IEC 23009-1**: MPEG-DASH.
* **RFC 959 / RFC 3659 / RFC 4217**: FTP, its extensions (`SIZE`, `REST STREAM`), and FTP over TLS.
* **Browser docs:** MDN and Chrome developer documentation for WebExtensions `downloads`, `webRequest`, `cookies`, `runtime.connectNative`, and *Native messaging* (manifest locations, size limits, allow-lists).
* **Python:** `asyncio` (TaskGroup, `to_thread`), `httpx` (streaming, timeouts, limits, proxies), `sqlite3` (WAL), `hashlib`, `email.header`, `urllib.parse`, `urllib.robotparser`.
* **Windows/macOS file metadata:** Zone.Identifier alternate data streams; `com.apple.quarantine` extended attribute.
* **Prior art to study (for design ideas, not code copying):** aria2 (C++ multi-source downloader), curl/libcurl multi interface, `axel`, `yt-dlp` (media extraction, HLS/DASH handling), `pySmartDL`, browser download managers' range-resume logic.

---

*End of expanded blueprint.*
```

### `run.py`

```python
"""Launch MyDM:  python run.py"""

from app.main import main

if __name__ == "__main__":
    main()
```

### `app/__init__.py`

```python
"""Desktop application layer (GUI + local IPC)."""
```

### `app/generate_icons.py`

```python
"""Generate the small 16x16 category/file icons (standard library only)."""

import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(HERE, 'icons')

# name -> (background, glyph color, shape)
ICONS = {
    'folder':    ('#d9a441', '#fff4d0', 'folder'),
    'archive':   ('#c9a227', '#fff8dc', 'zip'),
    'documents': ('#5b8fd6', '#ffffff', 'doc'),
    'music':     ('#b45bc9', '#ffffff', 'note'),
    'programs':  ('#d06262', '#ffffff', 'exe'),
    'video':     ('#4a9ad6', '#ffffff', 'play'),
    'unfinished':('#c98a3a', '#ffffff', 'half'),
    'finished':  ('#4faa6a', '#ffffff', 'check'),
    'grabber':   ('#8a6bc0', '#ffffff', 'globe'),
    'queues':    ('#5f8f9f', '#ffffff', 'queue'),
    'file':      ('#8a8f99', '#ffffff', 'file'),
    'image':     ('#5aa87a', '#ffffff', 'image'),
    'audio':     ('#b45bc9', '#ffffff', 'note'),
}

W = H = 16


def chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)


def rgb(hex_color):
    return tuple(int(hex_color[i:i+2], 16) for i in (1, 3, 5))


def make_icon(bg, fg, shape):
    back, front = rgb(bg), rgb(fg)
    px = [[back for _ in range(W)] for _ in range(H)]

    def rect(x0, y0, x1, y1, color):
        for y in range(max(0, y0), min(H, y1)):
            for x in range(max(0, x0), min(W, x1)):
                px[y][x] = color

    if shape == 'folder':
        rect(2, 4, 14, 13, front); rect(2, 3, 7, 5, front)
        rect(3, 6, 13, 7, back)
    elif shape == 'zip':
        rect(3, 2, 13, 14, front); rect(5, 3, 11, 4, back)
        rect(7, 5, 9, 12, back)
    elif shape == 'doc':
        rect(3, 2, 12, 14, front)
        for y in (5, 7, 9, 11):
            rect(5, y, 11, y + 1, back)
    elif shape == 'note':
        rect(6, 3, 7, 11, front); rect(7, 10, 11, 12, front)
        rect(4, 2, 8, 4, front)
    elif shape == 'exe':
        rect(3, 3, 13, 13, front); rect(5, 5, 11, 11, back)
        rect(6, 7, 10, 9, front)
    elif shape == 'play':
        rect(4, 3, 12, 13, front)
        rect(6, 5, 7, 11, back); rect(7, 5, 9, 7, back)
    elif shape == 'half':
        rect(3, 3, 13, 13, front); rect(8, 3, 13, 13, back)
    elif shape == 'check':
        rect(3, 8, 6, 11, front); rect(5, 10, 13, 6, front)
        rect(6, 11, 13, 7, front)
    elif shape == 'globe':
        rect(5, 2, 11, 14, front); rect(2, 5, 14, 11, front)
        rect(6, 3, 10, 13, back); rect(3, 6, 13, 10, back)
    elif shape == 'queue':
        for x in (3, 6, 9):
            rect(x, 4, x + 2, 12, front)
    elif shape == 'image':
        rect(2, 3, 14, 13, front); rect(3, 4, 13, 12, back)
        rect(4, 9, 7, 11, front); rect(9, 5, 12, 8, front)
    else:  # file
        rect(4, 2, 11, 14, front); rect(9, 2, 12, 5, back)

    raw = b''.join(b'\x00' + b''.join(bytes(px[y][x]) for x in range(W))
                   for y in range(H))
    ihdr = struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + \
        chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def main():
    os.makedirs(ICON_DIR, exist_ok=True)
    for name, (bg, fg, shape) in ICONS.items():
        with open(os.path.join(ICON_DIR, name + '.png'), 'wb') as fh:
            fh.write(make_icon(bg, fg, shape))
    print('wrote', len(ICONS), 'icons')


if __name__ == '__main__':
    main()
```

### `app/ipc.py`

```python
"""Local HTTP IPC used by the browser extension to talk to the running app.

The extension POSTs download requests to http://127.0.0.1:<port>/.  CORS is
open because the only listener is bound to localhost.  Native messaging (see
native_host/) forwards to these same endpoints.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


def _probe_size(item: tuple[str, str]) -> tuple[str, int]:
    url, referer = item
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Range": "bytes=0-0",
        "Accept-Encoding": "identity",
    }
    if referer:
        headers["Referer"] = referer
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                    timeout=3) as response:
            content_range = response.headers.get("Content-Range", "")
            if "/" in content_range:
                return url, int(content_range.rsplit("/", 1)[-1])
            length = response.headers.get("Content-Length", "")
            return url, int(length) if length.isdigit() else 0
    except Exception:
        return url, 0


class IPCServer:
    def __init__(self, engine, port: int = 20260, host: str = "127.0.0.1",
                 on_file_info=None):
        self.engine = engine
        self.port = port
        self.host = host
        self.on_file_info = on_file_info
        self.httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MyDM-IPC/1.0"

            def log_message(self, fmt, *args):  # keep the console tidy
                pass

            def _send(self, code: int, payload, content_type="application/json"):
                body = (payload if isinstance(payload, bytes)
                        else json.dumps(payload).encode("utf-8"))
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.end_headers()
                self.wfile.write(body)

            def _json_body(self) -> dict:
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    if length <= 0:
                        return {}
                    return json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    return {}

            def do_OPTIONS(self):
                self._send(204, b"")

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/ping":
                    self._send(200, {"ok": True, "name": "MyDM"})
                elif path == "/status":
                    self._send(200, {
                        "tasks": app.engine.list_tasks(),
                        "config": {
                            "download_dir": app.engine.dest_dir,
                            "threads": app.engine.threads,
                        },
                        "queues": app.engine.queues,
                        "global_speed": app.engine.rate_limiter.global_bucket.rate,
                    })
                elif path in ("/", "/index.html"):
                    self._send(200, _STATUS_PAGE.encode("utf-8"), "text/html; charset=utf-8")
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                path = urlparse(self.path).path
                if path == "/enqueue":
                    data = self._json_body()
                    url = data.get("url")
                    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                        self._send(400, {"ok": False, "error": "invalid url"})
                        return
                    headers = dict(data.get("headers") or {})
                    if data.get("referer") and not any(k.lower() == "referer" for k in headers):
                        headers["Referer"] = data["referer"]
                    if data.get("cookies") and not any(k.lower() == "cookie" for k in headers):
                        headers["Cookie"] = data["cookies"]
                    task = app.engine.add(
                        url=url,
                        filename=data.get("filename"),
                        headers=headers,
                        threads=data.get("threads"),
                        media=bool(data.get("media")),
                        source_url=data.get("source_url") or data.get("referer"),
                        queue_name=data.get("queue") or "Default",
                        speed_limit=float(data.get("speed_limit") or 0),
                        category=data.get("category") or "General",
                        scheduled_start=data.get("scheduled_start"),
                        scheduled_end=data.get("scheduled_end"),
                    )
                    self._send(200, {"ok": True, "id": task.id, "filename": task.filename})
                elif path == "/stream-sizes":
                    data = self._json_body()
                    from core.linkrefresh import estimate_stream_sizes
                    try:
                        items = estimate_stream_sizes(data.get("url", ""),
                                                      {"User-Agent": "Mozilla/5.0",
                                                       "Referer": data.get("referer", "")})
                        self._send(200, {"ok": True, "items": items})
                    except Exception as exc:
                        self._send(200, {"ok": False, "error": str(exc), "items": []})
                elif path == "/probe":
                    data = self._json_body()
                    urls = [u for u in (data.get("urls") or []) if isinstance(u, str)]
                    referer = data.get("referer") or ""
                    urls = urls[:12]
                    with ThreadPoolExecutor(max_workers=min(6, max(1, len(urls)))) as pool:
                        results = dict(pool.map(_probe_size, [(u, referer) for u in urls]))
                    self._send(200, {"ok": True, "sizes": results})
                elif path == "/file-info":
                    data = self._json_body()
                    if app.on_file_info:
                        app.on_file_info(data)
                    self._send(200, {"ok": True})
                elif path == "/control":
                    data = self._json_body()
                    ok = app.engine.control(
                        str(data.get("id", "")), str(data.get("action", "")),
                        url=data.get("url"), headers=data.get("headers"),
                        rate=data.get("rate"),
                    )
                    self._send(200 if ok else 404, {"ok": ok})
                elif path == "/global-speed":
                    app.engine.set_global_speed(float(self._json_body().get("rate") or 0))
                    self._send(200, {"ok": True})
                elif path == "/queues":
                    data = self._json_body()
                    if data.get("name"):
                        app.engine.create_queue(str(data["name"]), int(data.get("limit") or 3))
                    self._send(200, {"ok": True, "queues": app.engine.queues})
                elif path == "/categories":
                    self._send(200, {"ok": True,
                                     "rules": app.engine.category_router.rules})
                else:
                    self._send(404, {"error": "not found"})

        self._handler = Handler

    def start(self) -> bool:
        try:
            self.httpd = ThreadingHTTPServer((self.host, self.port), self._handler)
        except OSError:
            return False  # port already in use -> another instance is running
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True,
                                        name="ipc-server")
        self._thread.start()
        return True

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

    @property
    def address(self) -> str:
        return f"http://{self.host}:{self.port}"


_STATUS_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>MyDM</title><style>
body{font:14px system-ui;margin:32px;background:#12161c;color:#e6e8eb}
h1{margin-top:0}.pill{display:inline-block;padding:3px 9px;border-radius:99px;
background:#224;color:#9cf}.card{background:#1b212a;padding:14px 18px;border-radius:10px;margin:10px 0}
</style></head><body><h1>MyDM</h1>
<p>The desktop engine is <span class="pill">running</span> and listening on this address.</p>
<p>You can close this tab. Downloads captured by the browser extension will appear in the app.</p>
<div id="list"></div><script>
fetch('/status').then(r=>r.json()).then(d=>{
 document.getElementById('list').innerHTML = d.tasks.map(t=>
  `<div class="card"><b>${t.filename}</b><br>${Math.round(t.progress*100)}% · ${t.status}</div>`
 ).join('') || '<p>No downloads yet.</p>';
});</script></body></html>"""
```

### `app/main.py`

```python
"""IDM-style Tkinter UI for MyDM.

Layout mirrors the reference screenshot: dark toolbar, category tree on the
left, and a task list with File Name / Size / Status / Time left / Transfer
rate / Last Try Date / Description columns.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import DownloadEngine
from core.utils import (APPDATA_DIR, filename_from_url, format_eta, format_size,
                        format_speed, unique_path)
from app.ipc import IPCServer

APP_NAME = "MyDM"
CONFIG_PATH = os.path.join(APPDATA_DIR, "config.json")
DEFAULT_DOWNLOAD_DIR = os.path.join(os.path.expanduser("~"), "Downloads", "MyDM")

BG = "#2b2b2b"
HEADER_BG = "#1e1e1e"
TOOLBAR_BG = "#333333"
ROW_BG = "#252525"
FG = "#dcdcdc"
MUTED = "#9aa0a6"
ACCENT = "#3ddc84"

COLUMNS = ("id", "name", "size", "status", "eta", "rate", "date", "desc")
HEADINGS = {
    "id": ("", 0), "name": ("File Name", 340), "size": ("Size", 95),
    "status": ("Status", 110), "eta": ("Time left", 105),
    "rate": ("Transfer rate", 120), "date": ("Last Try D...", 115),
    "desc": ("Description", 260),
}


def load_config() -> dict:
    defaults = {"download_dir": DEFAULT_DOWNLOAD_DIR, "threads": 8,
                "max_concurrent": 3, "port": 20260, "global_speed": 0,
                "show_completion_notification": True}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            defaults.update(json.load(fh))
    except Exception:
        pass
    os.makedirs(defaults["download_dir"], exist_ok=True)
    return defaults


def save_config(config: dict) -> None:
    try:
        os.makedirs(APPDATA_DIR, exist_ok=True)
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(config, fh, indent=2)
    except Exception:
        pass


class AddUrlDialog(tk.Toplevel):
    def __init__(self, master, config: dict, queues: list[str]):
        super().__init__(master)
        self.title("Add URL")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        frame = ttk.Frame(self, padding=14)
        frame.grid(sticky="ew")
        self.columnconfigure(0, weight=1)

        ttk.Label(frame, text="URL:").grid(row=0, column=0, sticky="w")
        self.url = ttk.Entry(frame, width=58)
        self.url.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(2, 8))
        ttk.Label(frame, text="File name (optional):").grid(row=2, column=0, sticky="w")
        self.name = ttk.Entry(frame, width=42)
        self.name.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(2, 8))
        ttk.Label(frame, text="Captured from (source page, for link refresh):").grid(row=4, column=0,
                                                                                    sticky="w")
        self.source = ttk.Entry(frame, width=58)
        self.source.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(2, 8))

        ttk.Label(frame, text="Threads:").grid(row=6, column=0, sticky="w")
        self.threads = ttk.Spinbox(frame, from_=1, to=32, width=6)
        self.threads.set(str(config["threads"]))
        self.threads.grid(row=6, column=1, sticky="w")
        ttk.Label(frame, text="Queue:").grid(row=6, column=2, sticky="w", padx=(12, 0))
        self.queue = ttk.Combobox(frame, values=queues, width=12)
        self.queue.set(queues[0] if queues else "Default")
        self.queue.grid(row=6, column=3, sticky="w")
        ttk.Label(frame, text="Speed limit (KB/s):").grid(row=7, column=0, sticky="w")
        self.speed = ttk.Entry(frame, width=9)
        self.speed.insert(0, "0")
        self.speed.grid(row=7, column=1, sticky="w")

        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=4, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(buttons, text="Add", command=self._ok).pack(side="right")
        self.url.focus_set()
        self.bind("<Return>", lambda _: self._ok())

    def _ok(self):
        url = self.url.get().strip()
        if not url.startswith(("http://", "https://")):
            messagebox.showerror(APP_NAME, "Enter a http:// or https:// URL.", parent=self)
            return
        try:
            threads = int(self.threads.get())
            speed = float(self.speed.get() or 0) * 1024
        except ValueError:
            threads, speed = 8, 0
        self.result = {
            "url": url,
            "filename": self.name.get().strip() or None,
            "source_url": self.source.get().strip() or None,
            "threads": threads,
            "queue_name": self.queue.get().strip() or "Default",
            "speed_limit": speed,
        }
        self.destroy()


class FileInfoDialog(tk.Toplevel):
    """IDM-style modal shown when the in-page 'Download this video' button is clicked."""

    CATEGORIES = ("General", "Video", "Music", "Compressed", "Programs", "Documents", "Images")

    def __init__(self, master, config: dict, data: dict):
        super().__init__(master)
        self.title("Download File Info")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        self.config = config
        self.data = data
        self.filename = data.get("filename") or "download.mp4"

        f = ttk.Frame(self, padding=(12, 10))
        f.grid(sticky="ew")

        ttk.Label(f, text="URL").grid(row=0, column=0, sticky="w", pady=2)
        self.url = tk.Entry(f, width=68, bg="#1a1a1a", readonlybackground="#1a1a1a",
                            fg=FG, insertbackground=FG, relief="sunken")
        self.url.grid(row=0, column=1, columnspan=3, sticky="ew", pady=2)
        self.url.insert(0, data.get("url", ""))

        ttk.Label(f, text="Category").grid(row=1, column=0, sticky="w", pady=5)
        self.category = ttk.Combobox(f, values=list(self.CATEGORIES), width=28)
        # Browser-captured downloads get a category preselected; a plain URL
        # starts at General (XDM behaviour).
        self.category.set(data.get("category") or
                          ("Video" if data.get("source_url") else "General"))
        self.category.grid(row=1, column=1, sticky="w", pady=5)
        self.category.bind("<<ComboboxSelected>>", lambda _: self._update_path())
        ttk.Button(f, text="+", width=3, command=self._add_category).grid(
            row=1, column=2, sticky="w", padx=4)

        ttk.Label(f, text="Save As").grid(row=2, column=0, sticky="w", pady=5)
        self.save_as = ttk.Entry(f, width=56)
        self.save_as.grid(row=2, column=1, sticky="ew", pady=5)
        ttk.Button(f, text="...", width=4, command=self._browse).grid(
            row=2, column=2, sticky="w", padx=4)
        self.size_label = ttk.Label(f, text="", foreground=MUTED, width=14, anchor="center")
        self.size_label.grid(row=2, column=3, sticky="w", padx=(10, 0))

        self.remember = tk.BooleanVar(value=False)
        tk.Checkbutton(f, text='Remember this path for “Video” category', variable=self.remember,
                       bg=BG, fg=FG, selectcolor="#333", activebackground=BG,
                       activeforeground=FG).grid(row=3, column=1, columnspan=2, sticky="w")
        self.path_hint = ttk.Entry(f, width=48, state="readonly", foreground=MUTED)
        self.path_hint.grid(row=4, column=1, columnspan=2, sticky="w", pady=(2, 8))

        ttk.Label(f, text="Description").grid(row=5, column=0, sticky="w")
        self.description = ttk.Entry(f, width=68)
        self.description.grid(row=5, column=1, columnspan=3, sticky="ew", pady=(2, 8))
        if data.get("title"):
            self.description.insert(0, data["title"])

        buttons = ttk.Frame(f)
        buttons.grid(row=6, column=0, columnspan=4, pady=(6, 0))
        ttk.Button(buttons, text="Download Later", command=lambda: self._finish("later")).pack(
            side="left", padx=(0, 8))
        ttk.Button(buttons, text="Start Download", command=lambda: self._finish("start")).pack(
            side="left", padx=(0, 8))
        ttk.Button(buttons, text="Cancel", command=lambda: self._finish("cancel")).pack(side="left")

        self._update_path()
        self._probe_size()
        self.transient(master)
        self.grab_set()
        self.center(master)

    def center(self, master):
        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0,x)}+{max(0,y)}")

    def _folder(self) -> str:
        category = self.category.get()
        base = self.config["download_dir"]
        return base if category in ("General", "") else os.path.join(base, category)

    def _update_path(self):
        self.save_as.delete(0, "end")
        self.save_as.insert(0, os.path.join(self._folder(), self.filename))
        self.path_hint.config(state="normal")
        self.path_hint.delete(0, "end")
        self.path_hint.insert(0, self._folder())
        self.path_hint.config(state="readonly")

    def _add_category(self):
        value = simpledialog.askstring("New category", "Category name:", parent=self)
        if value:
            self.category.config(values=tuple(list(self.CATEGORIES) + [value]))
            self.category.set(value)
            self._update_path()

    def _browse(self):
        chosen = filedialog.asksaveasfilename(parent=self, initialdir=self._folder(),
                                              initialfile=self.filename)
        if chosen:
            self.save_as.delete(0, "end")
            self.save_as.insert(0, chosen)

    def _probe_size(self):
        import threading
        import urllib.request
        data = self.data

        def worker():
            size = 0
            headers = {"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"}
            if data.get("referer"):
                headers["Referer"] = data["referer"]
            if data.get("cookies"):
                headers["Cookie"] = data["cookies"]
            try:
                req = urllib.request.Request(data.get("url", ""), headers=headers)
                with urllib.request.urlopen(req, timeout=12) as response:
                    cr = response.headers.get("Content-Range", "")
                    if "/" in cr:
                        size = int(cr.rsplit("/", 1)[-1])
                    else:
                        size = int(response.headers.get("Content-Length", 0))
            except Exception:
                pass
            self.after(0, lambda: self.size_label.config(
                text=format_size(size) if size else "—"))

        threading.Thread(target=worker, daemon=True).start()

    def _finish(self, action):
        self.result = {
            "action": action,
            "url": self.data.get("url"),
            "filename": os.path.basename(self.save_as.get().strip()) or self.filename,
            "dest_path": self.save_as.get().strip(),
            "category": self.category.get(),
            "description": self.description.get().strip(),
            "referer": self.data.get("referer"),
            "source_url": self.data.get("source_url"),
            "cookies": self.data.get("cookies"),
            "remember": bool(self.remember.get()),
        }
        self.destroy()


class DuplicateDialog(tk.Toplevel):
    """XDM-style duplicate confirmation with details and three choices."""

    def __init__(self, master, filename: str, existing, same_url: bool):
        super().__init__(master)
        self.title("Download already exists")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        f = ttk.Frame(self, padding=14)
        f.grid(sticky="ew")
        kind = "This exact link is already in the list." if same_url else \
               "A download with the same name already exists."
        ttk.Label(f, text=kind, foreground=FG, wraplength=380).grid(
            row=0, column=0, columnspan=2, sticky="w")
        rows = [("Name", existing.filename), ("Size", format_size(existing.total_size)),
                ("Source", existing.source_url or existing.url)]
        for i, (label, value) in enumerate(rows, 1):
            ttk.Label(f, text=label + ":", foreground=MUTED).grid(row=i, column=0, sticky="w")
            ttk.Label(f, text=str(value)[:80], wraplength=300).grid(row=i, column=1, sticky="w")
        buttons = ttk.Frame(f)
        buttons.grid(row=4, column=0, columnspan=2, pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(buttons, text="Use numbered name",
                   command=lambda: self.finish("duplicate")).pack(side="right", padx=4)
        ttk.Button(buttons, text="Overwrite",
                   command=lambda: self.finish("overwrite")).pack(side="right")
        self.transient(master)
        self.grab_set()

    def finish(self, result):
        self.result = result
        self.destroy()


class DownloadCompleteWindow(tk.Toplevel):
    """Always-on-top completion notification that never steals focus."""

    def __init__(self, master, app: "App", data: dict):
        super().__init__(master)
        self.app = app
        self.attributes('-topmost', True)
        self.title("Download complete")
        self.configure(bg=BG)
        self.resizable(False, False)
        f = ttk.Frame(self, padding=14)
        f.grid(sticky="ew")
        ttk.Label(f, text=data["filename"], font=("Segoe UI", 10, "bold"),
                  wraplength=420).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(f, text=f"{format_size(data['size'])}  ·  {data['category']}",
                  foreground=MUTED).grid(row=1, column=0, columnspan=2, sticky="w")
        buttons = ttk.Frame(f)
        buttons.grid(row=2, column=0, columnspan=2, pady=(14, 0))
        ttk.Button(buttons, text="Open file",
                   command=lambda: self._act(self.app.open_file)).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Open folder",
                   command=lambda: self._act(self.app.open_folder)).pack(side="left", padx=(0, 6))
        if data.get("checksum_result"):
            ttk.Button(buttons, text="Verify checksum",
                       command=self._verify).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Don't show again",
                   command=self._dont_show).pack(side="right")
        self.geometry(f"+{master.winfo_rootx()+60}+{master.winfo_rooty()+60}")

    def _act(self, command):
        command()
        self.destroy()

    def _verify(self):
        messagebox.showinfo("Checksum", "Checksum verification is configured for this file.",
                            parent=self)
        self.destroy()

    def _dont_show(self):
        self.app.config["show_completion_notification"] = False
        save_config(self.app.config)
        self.destroy()


class DownloadProgressDialog(tk.Toplevel):
    """IDM-style live progress window shown when a download starts/resumes."""

    def __init__(self, master, app: "App", task_id: str):
        super().__init__(master)
        self.app = app
        self.task_id = task_id
        self.title("Download status")
        self.configure(bg=BG)
        self.geometry("720x520")
        self.minsize(640, 420)
        self._shown = {}
        self._details = True
        self._last_rate = ""
        self._last_eta = ""
        self._slots: list[dict] = []      # fixed connection slots (XDM style)
        self._slot_ids: dict[int, int] = {}
        self._shown_slots: tuple = ()

        tabs = ttk.Frame(self)
        tabs.pack(fill="x", padx=10, pady=(8, 4))
        self.tab_names = ("Download status", "Speed Limiter", "Options on completion")
        self.tab_buttons = []
        for i, name in enumerate(self.tab_names):
            btn = ttk.Button(tabs, text=name,
                             command=lambda n=name: self._select_tab(n))
            btn.pack(side="left", padx=(0, 4))
            self.tab_buttons.append((name, btn))

        box = ttk.LabelFrame(self, padding=(8, 6))
        box.pack(fill="x", padx=10, pady=4)
        self.url_var = tk.StringVar()
        tk.Entry(box, textvariable=self.url_var, state="readonly", width=78,
                 bg="#1a1a1a", readonlybackground="#1a1a1a", fg=FG,
                 insertbackground=FG, relief="sunken").grid(
                     row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        box.columnconfigure(1, weight=1)
        self.status_var = tk.StringVar(value="Queued...")
        self.size_var = tk.StringVar()
        self.done_var = tk.StringVar()
        self.rate_var = tk.StringVar()
        self.eta_var = tk.StringVar()
        self.resume_var = tk.StringVar()
        rows = [
            ("Status", self.status_var), ("File size", self.size_var),
            ("Downloaded", self.done_var), ("Transfer rate", self.rate_var),
            ("Time left", self.eta_var), ("Resume capability", self.resume_var),
        ]
        for i, (label, var) in enumerate(rows, start=1):
            ttk.Label(box, text=label + "  ", foreground=MUTED).grid(row=i, column=0, sticky="w")
            tk.Label(box, textvariable=var, bg=BG, fg=FG, anchor="w",
                     width=64).grid(row=i, column=1, sticky="w")

        self.progress = ttk.Progressbar(self, mode="determinate", maximum=100,
                                        style="Blue.Horizontal.TProgressbar")
        self.progress.pack(fill="x", padx=10, pady=8)

        actions = ttk.Frame(self)
        actions.pack(fill="x", padx=10, pady=(0, 6))
        self.details_btn = ttk.Button(actions, text="<< Hide details",
                                      command=self.toggle_details)
        self.details_btn.pack(side="left")
        # Pack Cancel first so the visual order becomes Pause | Cancel.
        ttk.Button(actions, text="Cancel", command=self.cancel).pack(side="right")
        self.pause_btn = ttk.Button(actions, text="Pause", command=self.toggle_pause)
        self.pause_btn.pack(side="right", padx=(0, 6))

        self.details = ttk.Frame(self)
        self.details.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.threads_label = ttk.Label(
            self.details, text="Start positions and download progress by connections",
            foreground=MUTED)
        self.threads_label.pack(anchor="w", pady=(2, 4))
        self.seg_canvas = tk.Canvas(self.details, height=16, bg="#1a1a1a",
                                    highlightthickness=0)
        self.seg_canvas.pack(fill="x", pady=(0, 6))
        cols = ("n", "done", "info")
        self.seg_tree = ttk.Treeview(self.details, columns=cols, show="headings", height=7)
        for col, text, width in (("n", "N.", 40), ("done", "Downloaded", 110),
                                 ("info", "Info", 420)):
            self.seg_tree.heading(col, text=text)
            self.seg_tree.column(col, width=width, anchor="w")
        self.seg_tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(self.details, orient="vertical", command=self.seg_tree.yview)
        self.seg_tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.protocol("WM_DELETE_WINDOW", self.withdraw)

    def _select_tab(self, name):
        if name == "Speed Limiter":
            messagebox.showinfo("Speed Limiter", "Use the Speed limit field in Add URL / Settings.",
                                parent=self)
        elif name == "Options on completion":
            messagebox.showinfo("Options on completion", "No post-download action is configured.",
                                parent=self)

    def toggle_details(self):
        self._details = not self._details
        if self._details:
            self.details.pack(fill="both", expand=True, padx=10, pady=(0, 8))
            self.details_btn.config(text="<< Hide details")
        else:
            self.details.pack_forget()
            self.details_btn.config(text="Show details >>")
        self.update_idletasks()
        self.geometry(f"{self.winfo_reqwidth()}x{self.winfo_reqheight()}")

    def toggle_pause(self):
        task = self.app.engine.get_task(self.task_id)
        if not task:
            return
        if task.status == "paused":
            task.resume()
            self.pause_btn.config(text="Pause")
        else:
            task.pause()
            self.pause_btn.config(text="Start")

    def cancel(self):
        # IDM-style: "Cancel" stops the transfer at its current offset and
        # closes this window, but keeps the job resumable.
        task = self.app.engine.get_task(self.task_id)
        if task and task.status in ("queued", "downloading"):
            task.pause()
        self.app._progress_dialogs.pop(self.task_id, None)
        self.destroy()

    def _set(self, var: tk.StringVar, value: str) -> None:
        """Only write when changed — avoids flicker/redraw."""
        if var.get() != value:
            var.set(value)

    def update_from(self, data: dict) -> None:
        if not self.winfo_exists():
            return
        pct_value = data["progress"] * 100
        pct = f"{pct_value:.2f}%"
        pct_int = int(pct_value)
        filename = data["filename"]
        title = f"{pct}% {filename}"
        if self.title() != title:
            self.title(title)
        self._set(self.url_var, data["url"])
        status_text = {
            "queued": "Queued...", "downloading": "Receiving data...",
            "completed": "Complete", "error": "Error", "canceled": "Canceled",
        }.get(data["status"], data["status"])
        if data["status"] == "downloading":
            status_text += f" ({pct})"
        elif data["status"] == "paused":
            status_text = pct
        self._set(self.status_var, status_text)
        self._set(self.size_var, format_size(data["size"]) if data["size"] else "—")
        downloaded = format_size(data["downloaded"])
        self._set(self.done_var, f"{downloaded}  ({pct})")
        # Hold the last meaningful rate/ETA while a transfer is stalled.
        if data["speed"] > 0 or data["status"] not in ("downloading", "paused"):
            self._last_rate = format_speed(data["speed"]) if data["speed"] else "—"
        self._set(self.rate_var, self._last_rate or "—")
        if data["status"] == "downloading":
            candidate = format_eta(data["eta"])
            if candidate and candidate != "0 sec":
                self._last_eta = candidate
            self._set(self.eta_var, self._last_eta or "0 sec")
        elif data["status"] == "paused":
            self._set(self.eta_var, self._last_eta or "")
        else:
            self._set(self.eta_var, "")   # clear on completion
        self._set(self.resume_var, "Yes" if data["ranges"] else "No")
        if int(self.progress["value"]) != pct_int:
            self.progress["value"] = pct
        button_text = "Start" if data["status"] == "paused" else "Pause"
        if self.pause_btn.cget("text") != button_text:
            self.pause_btn.config(text=button_text)
        count = len(data["segments"])
        label = f"Start positions and download progress by connections  ({count} threads)"
        if self.threads_label.cget("text") != label:
            self.threads_label.config(text=label)
        self._update_segments(data["segments"], data["status"], data["threads"])

    def _update_segments(self, segments: list[dict], task_status: str,
                         threads: int) -> None:
        """One rounded bar filled at absolute byte offsets + fixed connection slots."""
        canvas = self.seg_canvas
        canvas.delete("all")
        width = max(10, canvas.winfo_width())
        height = 16
        middle = height / 2
        canvas.create_line(1, middle, width - 1, middle, width=height - 4,
                           fill="#2f2f2f", capstyle="round")
        total = max(1, sum(max(1, s["end"] - s["start"] + 1) for s in segments))
        for seg in segments:
            done = seg["current"] - seg["start"]
            if done <= 0:
                continue
            length = max(1, seg["end"] - seg["start"] + 1)
            x0 = max(1, int(done / total * (width - 2)))
            x1 = min(width - 1, int((done + length) / total * (width - 2)) + 1)
            color = "#3ddc84" if seg["status"] == "done" else (
                "#c8a24b" if seg["status"] == "active" else "#5a8fd0")
            canvas.create_line(x0, middle, x1, middle, width=height - 4,
                               fill=color, capstyle="round")

        # Fixed N slots; a finished/failed piece keeps its slot until a new
        # piece takes it over, accumulating bytes across pieces (XDM style).
        while len(self._slots) < max(threads, 1):
            self._slots.append({"carried": 0, "id": None, "status": "finished", "bytes": 0})
        used = {sid for sid in self._slot_ids.values()}
        live_slots = set()
        for seg in segments:
            idx = seg["index"]
            slot = self._slot_ids.get(idx)
            if slot is None:
                free = next((i for i in range(len(self._slots)) if i not in used), None)
                if free is None:
                    self._slots.append({"carried": 0, "id": None,
                                        "status": "finished", "bytes": 0})
                    free = len(self._slots) - 1
                slot = free
                self._slot_ids[idx] = slot
                used.add(slot)
                old = self._slots[slot]
                if old["id"] is not None and old["bytes"]:
                    old["carried"] += old["bytes"]
            entry = self._slots[slot]
            entry["id"] = idx
            entry["bytes"] = seg["current"] - seg["start"]
            entry["status"] = seg["status"]
            live_slots.add(slot)
        for i, entry in enumerate(self._slots):
            if i not in live_slots:
                entry["status"] = "finished"

        snapshot = tuple((e["carried"] + e["bytes"], e["status"]) for e in self._slots)
        if snapshot == self._shown_slots:
            return
        self._shown_slots = snapshot
        for item in self.seg_tree.get_children():
            self.seg_tree.delete(item)
        for i, entry in enumerate(self._slots, 1):
            if task_status == "paused":
                info = "Disconnected"
            elif entry["status"] == "active":
                info = "Receiving data..."
            elif entry["status"] == "pending":
                info = "Connecting..."
            elif entry["status"] == "done" or entry["status"] == "finished":
                info = "Complete"
            else:
                info = "Error"
            self.seg_tree.insert("", "end", values=(
                i, format_size(entry["carried"] + entry["bytes"]), info,
            ))


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, config: dict):
        super().__init__(master)
        self.title("Options")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        f = ttk.Frame(self, padding=14)
        f.grid(sticky="ew")
        ttk.Label(f, text="Download folder:").grid(row=0, column=0, sticky="w")
        self.folder = ttk.Entry(f, width=46)
        self.folder.insert(0, config["download_dir"])
        self.folder.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 8))
        ttk.Button(f, text="Browse…", command=self._browse).grid(row=1, column=2, padx=6)
        ttk.Label(f, text="Default threads:").grid(row=2, column=0, sticky="w")
        self.threads = ttk.Spinbox(f, from_=1, to=32, width=6)
        self.threads.set(str(config["threads"]))
        self.threads.grid(row=2, column=1, sticky="w", pady=(2, 8))
        ttk.Label(f, text="Global speed limit (KB/s):").grid(row=3, column=0, sticky="w")
        self.speed = ttk.Entry(f, width=10)
        self.speed.insert(0, str(config.get("global_speed", 0) // 1024))
        self.speed.grid(row=3, column=1, sticky="w")
        ttk.Label(f, text="IPC port (restart to apply):").grid(row=4, column=0, sticky="w")
        self.port = ttk.Spinbox(f, from_=1024, to=65535, width=8)
        self.port.set(str(config["port"]))
        self.port.grid(row=4, column=1, sticky="w")
        b = ttk.Frame(f)
        b.grid(row=5, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(b, text="Save", command=self._ok).pack(side="right")

    def _browse(self):
        folder = filedialog.askdirectory(parent=self)
        if folder:
            self.folder.delete(0, "end")
            self.folder.insert(0, folder)

    def _ok(self):
        try:
            threads = int(self.threads.get())
            port = int(self.port.get())
            speed = float(self.speed.get() or 0) * 1024
        except ValueError:
            threads, port, speed = 8, 20260, 0
        self.result = {"download_dir": self.folder.get().strip(), "threads": threads,
                       "port": port, "global_speed": speed}
        self.destroy()


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.config = load_config()
        self.engine = DownloadEngine(
            dest_dir=self.config["download_dir"], threads=self.config["threads"],
            max_concurrent=self.config["max_concurrent"],
            global_speed_limit=self.config["global_speed"],
        )
        self._file_info_queue: queue.Queue[dict] = queue.Queue()
        self._progress_dialogs: dict[str, DownloadProgressDialog] = {}
        self._row_cache: dict[str, tuple] = {}
        self._held: dict[str, dict] = {}   # last good rate/ETA while a worker stalls
        self.ipc = IPCServer(
            self.engine, port=self.config["port"],
            on_file_info=lambda data: self._file_info_queue.put(data),
        )
        self._ipc_ok = self.ipc.start()
        self._rows: dict[str, str] = {}
        self._selected: str | None = None
        self._filter = "All Downloads"
        self._details_visible = False
        self._icons: dict[str, tk.PhotoImage] = {}
        icon_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'icons')
        for entry in os.listdir(icon_dir):
            if entry.endswith('.png'):
                self._icons[entry[:-4]] = tk.PhotoImage(file=os.path.join(icon_dir, entry))
        self._row_icons: dict[str, object] = {}
        self._completion_shown: set[str] = set()

        root.title(APP_NAME)
        root.geometry("1120x620")
        root.minsize(880, 460)
        root.configure(bg=BG)
        self._style()
        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(300, self.refresh)
        if not self._ipc_ok:
            root.after(400, lambda: messagebox.showwarning(
                APP_NAME, f"Port {self.config['port']} is in use. Browser capture may be "
                          "connected to another instance."))

    def _style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground="#3c3c3c")
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("TButton", background=TOOLBAR_BG, foreground=FG, padding=4)
        style.map("TButton", background=[("active", "#4a4a4a")])
        style.configure("Tool.TButton", background=HEADER_BG, foreground=FG, padding=(8, 6))
        style.configure("Treeview", background=ROW_BG, fieldbackground=ROW_BG,
                        foreground=FG, rowheight=22, borderwidth=0)
        style.configure("Treeview.Heading", background=TOOLBAR_BG, foreground=FG,
                        relief="groove", borderwidth=1, padding=(4, 4))
        style.map("Treeview", background=[("selected", "#2f6fb5")],
                  foreground=[("selected", "#ffffff")])
        style.configure("TScrollbar", background="#4a4a4a", troughcolor="#2b2b2b",
                        borderwidth=0, relief="flat", arrowcolor="#999999",
                        gripcount=0, darkcolor="#4a4a4a", lightcolor="#4a4a4a")
        style.configure("Blue.Horizontal.TProgressbar", background="#2d7dff",
                        lightcolor="#2d7dff", darkcolor="#1f5fd0",
                        troughcolor="#4a4a4a", bordercolor="#555")

    def _file_icon(self, filename: str):
        ext = os.path.splitext(filename or '')[1].lower()
        groups = {
            'video': ('.mp4', '.mkv', '.webm', '.avi', '.mov', '.m4v', '.flv',
                      '.m3u8', '.mpd', '.ts', '.wmv'),
            'audio': ('.mp3', '.m4a', '.wav', '.flac', '.ogg', '.aac', '.opus'),
            'archive': ('.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz', '.iso'),
            'programs': ('.exe', '.msi', '.apk', '.deb', '.rpm', '.dmg'),
            'documents': ('.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt',
                          '.pptx', '.txt', '.csv', '.rtf', '.epub'),
            'image': ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg'),
        }
        for name, extensions in groups.items():
            if ext in extensions:
                return self._icons.get(name)
        return self._icons.get('file')

    def _tool_button(self, parent, glyph: str, label: str, color: str, command):
        """IDM-style circular icon button with a clickable caption."""
        cell = tk.Frame(parent, bg=HEADER_BG)
        cell.pack(side="left", padx=3, pady=3)
        canvas = tk.Canvas(cell, width=44, height=44, bg=HEADER_BG,
                           highlightthickness=0)
        oval = canvas.create_oval(3, 3, 41, 41, outline=color, width=2)
        text_id = canvas.create_text(22, 23, text=glyph, fill=color,
                                     font=("Segoe UI Symbol", 18))
        canvas.pack()
        caption = tk.Label(cell, text=label, bg=HEADER_BG, fg=FG,
                           font=("Segoe UI", 8), width=12, wraplength=76)
        caption.pack()
        state = {"enabled": True}

        def invoke(_=None):
            if state["enabled"]:
                command()

        def enter(_=None):
            if state["enabled"]:
                canvas.itemconfig(oval, fill="#3a3a3a")

        def leave(_=None):
            canvas.itemconfig(oval, fill=HEADER_BG)

        def set_enabled(flag: bool):
            if state["enabled"] == flag:
                return
            state["enabled"] = flag
            canvas.itemconfig(oval, outline=color if flag else "#4a4a4a")
            canvas.itemconfig(text_id, fill=color if flag else "#5a5a5a")
            caption.config(fg=FG if flag else "#666666")

        for widget in (canvas, caption):
            widget.bind("<Button-1>", invoke)
            widget.bind("<Enter>", enter)
            widget.bind("<Leave>", leave)
        return set_enabled

    # ------------------------------------------------------------------ #
    def _build_ui(self):
        menubar = tk.Menu(self.root, bg=HEADER_BG, fg=FG, activebackground="#444")
        for label in ("Tasks", "File", "Downloads", "View", "Help", "Registration"):
            menu = tk.Menu(menubar, tearoff=0, bg="#333", fg=FG, activebackground="#444")
            menubar.add_cascade(label=label, menu=menu)
            if label == "Tasks":
                menu.add_command(label="Add URL…", command=self.add_url)
                menu.add_separator()
                menu.add_command(label="Exit", command=self.on_close)
            elif label == "File":
                menu.add_command(label="Open file", command=self.open_file)
                menu.add_command(label="Open folder", command=self.open_folder)
            elif label == "Downloads":
                menu.add_command(label="Resume", command=self.resume)
                menu.add_command(label="Stop", command=self.pause)
                menu.add_command(label="Delete", command=self.remove)
                menu.add_separator()
                menu.add_command(label="Refresh link", command=self.refresh_link)
            elif label == "View":
                menu.add_command(label="Details", command=self.toggle_details)
            elif label == "Help":
                menu.add_command(label="About", command=self.about)
            elif label == "Registration":
                menu.add_command(label="About this build", command=self.about)
        self.root.config(menu=menubar)

        toolbar = tk.Frame(self.root, bg=HEADER_BG, height=80)
        toolbar.pack(fill="x", side="top")
        toolbar.pack_propagate(False)
        actions = [
            ("Add URL", "＋", "#6abf69", self.add_url),
            ("Resume", "▶", "#4a9ad6", self.resume),
            ("Stop", "⏸", "#8a8f99", self.pause),
            ("Stop All", "■", "#8a8f99", self.stop_all),
            ("Delete", "✕", "#d06a6a", self.remove),
            ("Delete C...", "✖", "#d06a6a", self.clear_completed),
            ("Options", "⚙", "#a08ad0", self.settings),
            ("Scheduler", "◷", "#caa04a", self.scheduler),
            ("Start Qu...", "▶", "#5aa6c8", self.start_queue),
            ("Stop Qu...", "■", "#5aa6c8", self.stop_queue),
            ("Grabber", "⌁", "#c08ad0", self.grabber),
            ("Tell a Friend", "♥", "#d08aaa", self.about),
        ]
        self._actions: dict[str, object] = {}
        for index, (label, glyph, color, command) in enumerate(actions):
            if index in (6, 8, 10):
                tk.Frame(toolbar, bg="#4a4a4a", width=1).pack(
                    side="left", fill="y", padx=5, pady=10)
            self._actions[label] = self._tool_button(toolbar, glyph, label, color, command)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        left = tk.Frame(body, bg=BG, width=200)
        left.pack(side="left", fill="y", padx=(4, 0), pady=4)
        left.pack_propagate(False)
        tk.Label(left, text="Categories", bg=BG, fg=MUTED,
                 font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=6, pady=(2, 4))
        self.cat_tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.cat_tree.pack(fill="both", expand=True)
        category_icons = {
            "All Downloads": "folder", "Compressed": "archive",
            "Documents": "documents", "Music": "music",
            "Programs": "programs", "Video": "video",
            "Unfinished": "unfinished", "Finished": "finished",
            "Grabber projects": "grabber", "Queues": "queues",
        }
        for key, label in [
            ("All Downloads", "All Downloads"), ("Compressed", "Compressed"),
            ("Documents", "Documents"), ("Music", "Music"),
            ("Programs", "Programs"), ("Video", "Video"),
            ("Unfinished", "Unfinished"), ("Finished", "Finished"),
            ("Grabber projects", "Grabber projects"), ("Queues", "Queues"),
        ]:
            parent = "" if key in ("All Downloads", "Unfinished", "Finished",
                                   "Grabber projects", "Queues") else "All Downloads"
            self.cat_tree.insert(parent, "end", iid=key, text=label,
                                 image=self._icons.get(category_icons[key]))
        self.cat_tree.selection_set("All Downloads")
        self.cat_tree.bind("<<TreeviewSelect>>", self._on_category)

        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        columns_frame = tk.Frame(right, bg=ROW_BG)
        columns_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(columns_frame, columns=COLUMNS, show="headings",
                                 selectmode="browse")
        for col in COLUMNS:
            text, width = HEADINGS[col]
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w", stretch=(col == "name"))
        self.tree.column("id", width=0, stretch=False)
        self.tree.tag_configure("odd", background="#2a2a2a")
        vsb = ttk.Scrollbar(columns_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(columns_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        columns_frame.rowconfigure(0, weight=1)
        columns_frame.columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _: self.open_file())
        self.tree.bind("<Button-3>", self._context_menu)
        self.tree.bind("<Control-a>", lambda _: self._select_all())
        self.tree.bind("<Escape>", lambda _: self._clear_selection())
        self.tree.bind("<Delete>", lambda _: self.remove())
        self.tree.bind("<Return>", lambda _: self.open_file())

        self.detail = ttk.LabelFrame(right, text="Details", padding=(8, 4))
        self.detail_url = ttk.Label(self.detail, text="", foreground=MUTED)
        self.detail_url.pack(fill="x", anchor="w")
        self.detail_bar = ttk.Progressbar(self.detail, mode="determinate", maximum=100,
                                          style="Blue.Horizontal.TProgressbar")
        self.detail_bar.pack(fill="x", pady=4)
        self.detail_seg = ttk.Label(self.detail, text="", foreground=MUTED)
        self.detail_seg.pack(fill="x", anchor="w")

        self.status_var = tk.StringVar(value="Ready")
        tk.Label(self.root, textvariable=self.status_var, bg=HEADER_BG, fg=MUTED,
                 anchor="w", padx=8, pady=3).pack(fill="x", side="bottom")

    # ------------------------------------------------------------------ #
    def _on_category(self, _event=None):
        selection = self.cat_tree.selection()
        self._filter = selection[0] if selection else "All Downloads"

    def _select_all(self):
        for iid in self.tree.get_children():
            self.tree.selection_add(iid)
        self._on_select()

    def _clear_selection(self):
        self.tree.selection_remove(self.tree.selection())
        self._on_select()

    def _on_select(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            self._selected = None
        else:
            values = self.tree.item(selection[0], "values")
            self._selected = values[0] if values else None
        self._update_actions()

    def _update_actions(self):
        """XDM-style: disable actions that make no sense for the selected row."""
        task = self._selected_task()
        status = task.status if task else None
        active = status in ("downloading", "queued")
        finished = status == "completed"
        states = {
            "Resume": status in ("paused", "error", "queued", "canceled"),
            "Stop": active,
            "Stop All": True,
            "Delete": bool(task),
            "Delete C...": True,
            "Refresh link": status in ("paused", "error", "canceled"),
            "Open file": finished,
            "Open folder": finished,
        }
        for label, enabled in states.items():
            setter = self._actions.get(label)
            if setter:
                setter(enabled)

    def _context_menu(self, event):
        self.tree.selection_set(self.tree.identify_row(event.y))
        self._on_select()
        task = self._selected_task()
        status = task.status if task else None
        finished = status == "completed"
        stopped = status in ("paused", "error", "canceled")
        menu = tk.Menu(self.root, tearoff=0, bg="#333", fg=FG,
                       activebackground="#444", activeforeground=FG)

        def item(label, command=None, enabled=True):
            menu.add_command(label=label, command=command,
                             state="normal" if enabled else "disabled")

        item("Open", self.open_file, finished)
        item("Open with...", self._open_with, finished)
        item("Open folder", self.open_folder, finished)
        menu.add_separator()
        item("Move/Rename (Ctrl-M)", self._move_rename, bool(task))
        menu.add_separator()
        item("Redownload", self._redownload, bool(task))
        item("Resume Download", self.resume, stopped)
        item("Stop Download", self.pause, status in ("downloading", "queued"))
        item("Refresh download address", self.refresh_link, stopped)
        menu.add_separator()
        item("Remove", self.remove, bool(task))
        menu.add_separator()
        queue_menu = tk.Menu(menu, tearoff=0, bg="#333", fg=FG)
        for name in self.engine.queues:
            queue_menu.add_command(label=name,
                                   command=lambda n=name: self._add_to_queue(n))
        menu.add_cascade(label="Add to queue", menu=queue_menu, state="normal" if task else "disabled")
        item("Delete from queue", None, False)
        menu.add_separator()
        double_menu = tk.Menu(menu, tearoff=0, bg="#333", fg=FG)
        for label, command in (("Open file", self.open_file),
                               ("Open folder", self.open_folder),
                               ("Nothing", lambda: None)):
            double_menu.add_command(label=label, command=command)
        menu.add_cascade(label="On Double click", menu=double_menu)
        menu.add_separator()
        item("Properties", self._properties, bool(task))
        menu.tk_popup(event.x_root, event.y_root)

    def _open_with(self):
        task = self._selected_task()
        if task:
            path = task.final_path
            if os.path.exists(path):
                self._open(path)

    def _move_rename(self):
        task = self._selected_task()
        if not task:
            return
        chosen = filedialog.asksaveasfilename(parent=self.root,
                                              initialdir=os.path.dirname(task.final_path or ""),
                                              initialfile=os.path.basename(task.final_path or task.filename))
        if chosen:
            try:
                if os.path.exists(task.final_path):
                    os.rename(task.final_path, chosen)
                task.final_path = chosen
                task.filename = os.path.basename(chosen)
                self._persist_selected()
            except OSError as exc:
                messagebox.showerror(APP_NAME, str(exc), parent=self.root)

    def _redownload(self):
        task = self._selected_task()
        if not task:
            return
        data = {"url": task.url, "filename": task.filename, "source_url": task.source_url,
                "headers": task.headers, "threads": task.thread_count,
                "queue_name": task.queue_name}
        self.engine.control(task.id, "remove")
        new = self.engine.add(**data)
        self._selected = new.id
        self.open_progress_dialog(new.id)

    def _add_to_queue(self, name: str):
        task = self._selected_task()
        if task:
            task.queue_name = name
            task._persist_job()

    def _properties(self):
        task = self._selected_task()
        if not task:
            return
        d = task.to_dict()
        messagebox.showinfo("Properties",
                            f"Name: {d['filename']}\nURL: {d['url']}\n"
                            f"Size: {format_size(d['size'])}\nStatus: {d['status']}\n"
                            f"Threads: {d['threads']}\nSource: {d.get('source_url') or '-'}",
                            parent=self.root)

    def _persist_selected(self):
        task = self._selected_task()
        if task:
            task._persist_job()

    def _visible(self, task: dict) -> bool:
        if self._filter == "All Downloads" or self._filter == "Queues":
            return True
        if self._filter == "Unfinished":
            return task["status"] in ("queued", "downloading", "paused", "error")
        if self._filter == "Finished":
            return task["status"] == "completed"
        if self._filter == "Grabber projects":
            return False
        return task.get("category") == self._filter

    def refresh(self):
        # File-info requests arrive from the IPC thread; open dialogs here on
        # the Tk main thread (calling Tk from another thread is unsafe).
        while not self._file_info_queue.empty():
            try:
                self.show_file_info(self._file_info_queue.get_nowait())
            except queue.Empty:
                break
        tasks = self.engine.list_tasks()
        seen = set()
        total_speed = 0.0
        active = 0
        for task in tasks:
            seen.add(task["id"])
            iid = self._rows.get(task["id"])
            if iid is None:
                iid = self.tree.insert("", "end", values=("",))
                self._rows[task["id"]] = iid
            try:
                stamp = task.get("started_at") or task.get("created_at") or time.time()
                when = time.strftime("%b %d %H:%M", time.localtime(stamp))
            except Exception:
                when = ""
            pct = f"{task['progress'] * 100:.2f}%"
            rate = format_speed(task["speed"]) if task["speed"] else ""
            size = format_size(task["size"]) if task["size"] else ""
            desc = task["url"] if not task["error"] else task["error_code"] + ": " + task["error"]
            # Hold the last known speed/ETA/size while a worker is stalled.
            held = self._held.setdefault(task["id"], {"rate": "", "eta": "", "size": ""})
            if task["speed"] > 0 or task["status"] not in ("downloading", "paused"):
                held["rate"] = rate
            else:
                rate = held["rate"]
            if task["status"] == "downloading":
                candidate = format_eta(task["eta"])
                if candidate and candidate != "0 sec":
                    held["eta"] = candidate
                eta = held["eta"] or "0 sec"
            elif task["status"] == "paused":
                eta = held["eta"] or ""
            else:
                eta = ""            # completed/canceled/error: clear time left
            if size:
                held["size"] = size
            else:
                size = held["size"]
            # Status is just the percentage while active (IDM style).
            status_text = (pct if task["status"] in ("downloading", "paused")
                           else task["status"])
            cached = self._row_cache.get(task["id"])
            values = (task["id"], task["filename"], size, status_text,
                      eta, rate, when, desc)
            if values != cached:
                self.tree.item(iid, values=values)
                self._row_cache[task["id"]] = values
            icon = self._file_icon(task["filename"])
            if self._row_icons.get(task["id"]) is not icon:
                self.tree.item(iid, image=icon)
                self._row_icons[task["id"]] = icon
            if task["status"] == "downloading":
                total_speed += task["speed"]
                active += 1
            elif task["status"] == "completed" and \
                    task["id"] not in self._completion_shown and \
                    self.config.get("show_completion_notification", True):
                self._completion_shown.add(task["id"])
                DownloadCompleteWindow(self.root, self, task)
            if not self._visible(task):
                self.tree.detach(iid)
            else:
                self.tree.reattach(iid, "", "end")
        for task_id, iid in list(self._rows.items()):
            if task_id not in seen:
                self.tree.delete(iid)
                del self._rows[task_id]
                self._row_cache.pop(task_id, None)
                self._held.pop(task_id, None)
                self._row_icons.pop(task_id, None)

        for task_id, dialog in list(self._progress_dialogs.items()):
            if not dialog.winfo_exists():
                del self._progress_dialogs[task_id]
                continue
            current = next((t for t in tasks if t["id"] == task_id), None)
            if current:
                if current["status"] in ("completed", "canceled"):
                    self._progress_dialogs.pop(task_id, None)
                    try:
                        dialog.after(0, dialog.destroy)
                    except Exception:
                        pass
                else:
                    dialog.update_from(current)

        self._update_actions()
        if self._details_visible and self._selected:
            task = self.engine.get_task(self._selected)
            if task:
                d = task.to_dict()
                self.detail_url.config(text=task.url)
                self.detail_bar["value"] = d["progress"] * 100
                self.detail_seg.config(text=(
                    f"{d['status']} · {len(d['segments'])} segment(s) · "
                    f"{format_size(d['downloaded'])}/{format_size(d['size'])} · "
                    f"source: {d.get('source_url') or '—'}"))
        limit = self.engine.rate_limiter.global_bucket.rate
        self.status_var.set(
            f"{len(tasks)} download(s) · {active} active · {format_speed(total_speed)}"
            + (f" (cap {format_speed(limit)})" if limit else "")
            + f"   |   IPC {self.ipc.address if self._ipc_ok else 'offline'}"
        )
        self.root.after(300, self.refresh)

    # ------------------------------------------------------------------ #
    def _selected_task(self):
        return self.engine.get_task(self._selected) if self._selected else None

    def _check_duplicate(self, filename: str, dest_dir: str, url: str = "") -> str | None:
        """Return the filename to use, prompting only for in-UI name clashes."""
        matches = []
        for task in self.engine.tasks:
            task_dir = task.dest_dir or self.config["download_dir"]
            if (os.path.normcase(os.path.normpath(task_dir)) ==
                    os.path.normcase(os.path.normpath(dest_dir)) and
                    task.filename.lower() == filename.lower()):
                matches.append(task)
        if matches:
            same_url = any((t.url or "").rstrip('/') == url.rstrip('/')
                           for t in matches if url)
            dialog = DuplicateDialog(self.root, filename, matches[0], same_url)
            self.root.wait_window(dialog)
            choice = dialog.result
            if not choice:
                return None
            if choice == "overwrite":
                for task in matches:
                    self.engine.control(task.id, "remove")
                target = os.path.join(dest_dir, filename)
                if os.path.exists(target):
                    try:
                        os.remove(target)
                    except OSError:
                        pass
                return filename
            known = {os.path.join(dest_dir, t.filename) for t in self.engine.tasks}
            return os.path.basename(unique_path(os.path.join(dest_dir, filename), known))

        # File exists on disk but not in the UI list -> auto-number, no prompt.
        target = os.path.join(dest_dir, filename)
        if os.path.exists(target):
            return os.path.basename(unique_path(target))
        return filename

    def show_file_info(self, data: dict):
        dialog = FileInfoDialog(self.root, self.config, data)
        self.root.wait_window(dialog)
        result = dialog.result
        if not result or result["action"] == "cancel":
            return
        dest_dir = os.path.dirname(result["dest_path"]) or self.config["download_dir"]
        os.makedirs(dest_dir, exist_ok=True)
        headers = {}
        if result.get("referer"):
            headers["Referer"] = result["referer"]
        if result.get("cookies"):
            headers["Cookie"] = result["cookies"]
        filename = self._check_duplicate(result["filename"], dest_dir, result["url"])
        if not filename:
            return
        task = self.engine.add(
            result["url"], filename=filename, dest_dir=dest_dir,
            headers=headers, category=result["category"],
            source_url=result.get("source_url") or result.get("referer"),
        )
        if result["action"] == "later":
            task.status = "paused"
        else:
            self.open_progress_dialog(task.id)
        if result.get("remember"):
            self.config.setdefault("category_paths", {})[result["category"]] = dest_dir
            save_config(self.config)

    def open_progress_dialog(self, task_id: str):
        dialog = self._progress_dialogs.get(task_id)
        if dialog is None or not dialog.winfo_exists():
            dialog = DownloadProgressDialog(self.root, self, task_id)
            self._progress_dialogs[task_id] = dialog
        else:
            dialog.deiconify()
            dialog.lift()
        task = self.engine.get_task(task_id)
        if task:
            dialog.update_from(task.to_dict())

    def add_url(self):
        dialog = AddUrlDialog(self.root, self.config, list(self.engine.queues.keys()))
        self.root.wait_window(dialog)
        if not dialog.result:
            return
        options = dict(dialog.result)
        dest_dir = options.get("dest_dir") or self.config["download_dir"]
        os.makedirs(dest_dir, exist_ok=True)
        name = options.get("filename") or filename_from_url(options["url"])
        resolved = self._check_duplicate(name, dest_dir, options["url"])
        if not resolved:
            return
        options["filename"] = resolved
        self.engine.add(**options)

    def resume(self):
        task = self._selected_task()
        if not task:
            return
        if task.status in ("error", "canceled"):
            task.status = "queued"
            task._cancel.clear()
            task._paused.clear()
            task._done.clear()
            task._refresh_attempted = False
            task.segments = []
            threading.Thread(target=task.run, daemon=True,
                             name=f"retry-{task.id[:6]}").start()
        else:
            task.resume()
        self.open_progress_dialog(task.id)

    def pause(self):
        task = self._selected_task()
        if task:
            task.pause()

    def stop_all(self):
        for task in list(self.engine.tasks):
            task.cancel()

    def cancel(self):
        # Same as the popup: stop at the current offset and keep all chunks.
        task = self._selected_task()
        if task and task.status in ("queued", "downloading"):
            task.pause()

    def remove(self):
        task = self._selected_task()
        if task:
            self.engine.control(task.id, "remove")

    def clear_completed(self):
        for task in list(self.engine.tasks):
            if task.status == "completed":
                self.engine.control(task.id, "remove")

    def refresh_link(self):
        task = self._selected_task()
        if not task:
            return
        if not task.source_url:
            messagebox.showinfo(APP_NAME, "No capture page is stored for this download.",
                                parent=self.root)
            return
        self.status_var.set("Refreshing link from capture page…")
        self.root.update_idletasks()
        new_url = task.refresh_from_source()
        if new_url:
            task.error = ""
            task.error_code = ""
            task.status = "paused"
            messagebox.showinfo(APP_NAME, "Fresh link found and installed.\nPress Resume to continue.",
                                parent=self.root)
        else:
            messagebox.showwarning(APP_NAME, "Could not find a working link on the capture page.",
                                   parent=self.root)

    def toggle_details(self):
        self._details_visible = not self._details_visible
        if self._details_visible:
            self.detail.pack(fill="x", side="bottom", padx=2, pady=2)
        else:
            self.detail.pack_forget()

    def scheduler(self):
        task = self._selected_task()
        if not task:
            return
        value = simpledialog.askstring("Scheduler", "Start after (minutes from now):",
                                       parent=self.root)
        if value and value.isdigit():
            task.scheduled_start = time.time() + int(value) * 60
            task.status = "queued"
            messagebox.showinfo(APP_NAME, f"Scheduled in {value} minute(s).", parent=self.root)

    def start_queue(self):
        for task in list(self.engine.tasks):
            if task.queue_name == "Default" and task.status in ("paused", "error"):
                task.resume()

    def stop_queue(self):
        for task in list(self.engine.tasks):
            if task.queue_name == "Default":
                task.cancel()

    @staticmethod
    def grabber():
        messagebox.showinfo("Grabber", "Site grabber is not implemented in this build.")

    def settings(self):
        dialog = SettingsDialog(self.root, self.config)
        self.root.wait_window(dialog)
        if dialog.result:
            self.config.update(dialog.result)
            save_config(self.config)
            self.engine.dest_dir = self.config["download_dir"]
            self.engine.threads = self.config["threads"]
            self.engine.set_global_speed(self.config["global_speed"])
            os.makedirs(self.config["download_dir"], exist_ok=True)
            messagebox.showinfo(APP_NAME, "Settings saved. Port changes need a restart.",
                                parent=self.root)

    def open_file(self):
        task = self._selected_task()
        if task:
            path = task.final_path or os.path.join(self.config["download_dir"], task.filename)
            if os.path.exists(path):
                self._open(path)

    def open_folder(self):
        task = self._selected_task()
        folder = None
        if task and task.final_path and os.path.isdir(os.path.dirname(task.final_path)):
            folder = os.path.dirname(task.final_path)
        self._open(folder or self.config["download_dir"])

    @staticmethod
    def _open(path: str):
        try:
            if sys.platform == "win32":
                os.startfile(path)  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.run(["open", path], check=False)
            else:
                subprocess.run(["xdg-open", path], check=False)
        except Exception:
            pass

    def about(self):
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME}\n\nIDM-style segmented downloader with browser capture, "
            "streaming-video detection and automatic expired-link refresh.\n\n"
            f"IPC: {self.ipc.address if self._ipc_ok else 'offline'}\n"
            f"Downloads: {self.config['download_dir']}",
        )

    def on_close(self):
        self.engine.shutdown()
        self.ipc.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
```

### `core/__init__.py`

```python
"""Core download engine for MyDM."""

from .categories import CategoryRouter
from .downloader import DownloadEngine, DownloadTask, Probe, Segment
from .media import download_media, is_manifest_url, parse_m3u8, parse_mpd
from .ratelimit import RateLimiter, TokenBucket
from .state import StateStore

__all__ = [
    "DownloadEngine", "DownloadTask", "Segment", "Probe",
    "StateStore", "RateLimiter", "TokenBucket", "CategoryRouter",
    "download_media", "is_manifest_url", "parse_m3u8", "parse_mpd",
]
```

### `core/categories.py`

```python
"""Ordered category rules that route completed files into folders."""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

DEFAULT_RULES = [
    {"name": "Video", "folder": "Video",
     "extensions": "mp4 mkv webm avi mov flv wmv m4v ts m3u8 mpd"},
    {"name": "Music", "folder": "Music",
     "extensions": "mp3 flac wav ogg m4a aac opus"},
    {"name": "Archives", "folder": "Compressed",
     "extensions": "zip rar 7z tar gz bz2 xz zst iso"},
    {"name": "Programs", "folder": "Programs",
     "extensions": "exe msi apk deb rpm dmg appimage"},
    {"name": "Documents", "folder": "Documents",
     "extensions": "pdf doc docx xls xlsx ppt pptx csv txt odt rtf epub"},
    {"name": "Images", "folder": "Images",
     "extensions": "jpg jpeg png gif webp bmp svg tiff"},
]


class CategoryRouter:
    def __init__(self, base_dir: str, rules: list[dict] | None = None):
        self.base_dir = base_dir
        self.rules = rules if rules is not None else DEFAULT_RULES

    def route(self, filename: str, url: str = "", content_type: str = "",
              size: int = 0) -> tuple[str, str | None]:
        """Return ``(category_name, destination_folder)`` for a completed file."""
        ext = os.path.splitext(filename)[1].lower().lstrip(".")
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            host = ""
        for rule in self.rules:
            if not _matches(rule, ext, mime, host, size):
                continue
            name = rule.get("name", "General")
            folder = rule.get("folder")
            if not folder:
                return name, None
            folder = folder.replace("{category}", name)
            if not os.path.isabs(folder):
                folder = os.path.join(self.base_dir, folder)
            return name, folder
        return "General", None


def _matches(rule: dict, ext: str, mime: str, host: str, size: int) -> bool:
    extensions = rule.get("extensions")
    if extensions:
        allowed = {e.lower().lstrip(".") for e in str(extensions).split()}
        if ext not in allowed:
            return False
    mimes = rule.get("mime")
    if mimes:
        patterns = str(mimes).split()
        if not any(mime.startswith(p.rstrip("*")) for p in patterns):
            return False
    domains = rule.get("domains")
    if domains:
        patterns = str(domains).split()
        if not any(host == p or host.endswith("." + p.lstrip("*.")) for p in patterns):
            return False
    minimum = rule.get("min_size")
    if minimum and size < int(minimum):
        return False
    maximum = rule.get("max_size")
    if maximum and size > int(maximum):
        return False
    return True
```

### `core/downloader.py`

```python
"""Multithreaded, resumable, persistent HTTP download engine.

Implements blueprint sections 1.1, 1.2, 2.1, 3 and 4.4:

  * capability probe (HEAD/Range) with 206/200 validation
  * byte-range slices across a worker pool with **dynamic midpoint splitting**
  * SQLite-backed job/segment state with crash recovery
  * ETag / Last-Modified validator awareness
  * token-bucket rate limiting, category routing, queues and scheduling
  * graceful handling of 416, signed-URL refresh, disk-space checks
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import queue
import random
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

from .categories import CategoryRouter
from .linkrefresh import decode_token, discover_links, fetch_page, fingerprint, rank_links
from .media import is_manifest_url
from .ratelimit import RateLimiter
from .state import StateStore, decode_headers, encode_headers
from .utils import (
    format_size,
    now,
    normalize_headers,
    resolve_filename,
    unique_path,
)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
CHUNK = 128 * 1024   # bounded in-flight read so pause never waits on a huge block
PROBE_LEN = 3 * 1024 * 1024       # probe fetches 3 MiB so the transfer really starts
PROBE_TIMEOUT = 20
READ_TIMEOUT = 40
MIN_SPLIT_BYTES = 256 * 1024   # XDM-style: small tails can be split/raced instead of stalling
PERSIST_INTERVAL = 1024 * 1024

# Common two-label public suffixes; used when deriving a parent-site Referer
# from a CDN subdomain such as vcdn.porndd.com.
_TWO_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "org.au",
    "co.nz", "co.jp", "co.kr", "com.br", "com.cn", "com.mx",
}


@dataclass
class Segment:
    index: int
    start: int
    end: int                     # inclusive
    current: int = 0             # next byte to request
    downloaded: int = 0          # bytes written this run
    status: str = "pending"      # pending | active | done | error
    error: str = ""
    error_code: str = ""
    retries: int = 0
    worker_id: str = ""
    next_persist: int = PERSIST_INTERVAL

    def __post_init__(self):
        if not self.current:
            self.current = self.start

    @property
    def remaining(self) -> int:
        return max(0, self.end - self.current + 1)

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    def to_dict(self) -> dict:
        return {
            "index": self.index, "start": self.start, "end": self.end,
            "current": self.current, "downloaded": self.downloaded,
            "status": self.status, "error": self.error,
            "error_code": self.error_code, "retries": self.retries,
        }


@dataclass
class Probe:
    size: int
    ranges: bool
    etag: str = ""
    last_modified: str = ""
    final_url: str = ""
    content_type: str = ""
    content_disposition: str = ""
    head_bytes: bytes = b""      # first PROBE_LEN bytes, already downloaded


class DownloadTask:
    """A single file download with dynamically managed byte-range segments."""

    def __init__(
        self,
        url: str,
        dest_dir: str,
        filename: str | None = None,
        threads: int = 8,
        headers: dict | None = None,
        on_update=None,
        *,
        store: StateStore | None = None,
        rate_limiter: RateLimiter | None = None,
        category_router: CategoryRouter | None = None,
        queue_name: str = "Default",
        speed_limit: float = 0.0,
        scheduled_start: float | None = None,
        scheduled_end: float | None = None,
        category: str = "General",
        checksum: dict | None = None,
        recover: dict | None = None,
        media: bool = False,
        source_url: str | None = None,
    ):
        self.id = uuid.uuid4().hex
        self.url = url
        self.dest_dir = dest_dir
        self.requested_filename = filename
        self.filename = filename or "download"
        self.thread_count = max(1, min(32, int(threads or 8)))
        self.headers = normalize_headers(headers)
        self.headers.setdefault("User-Agent", DEFAULT_UA)
        self.on_update = on_update
        self.store = store
        self.rate_limiter = rate_limiter or RateLimiter()
        self.category_router = category_router
        self.queue_name = queue_name
        self.speed_limit = float(speed_limit or 0)
        self.scheduled_start = scheduled_start
        self.scheduled_end = scheduled_end
        self.category = category
        self.checksum = checksum or {}
        self.checksum_result = ""
        self.media = media
        self.source_url = source_url or ""
        self._refresh_attempted = False
        self._resume_at = 0.0
        self._last_data_at = 0.0
        self._speed_ema = 0.0
        self._segments_dirty = False
        self._last_seg_checkpoint = 0.0

        self.total_size: int = 0
        self.support_range: bool = False
        self.final_url: str = ""
        self.content_type: str = ""
        self.etag: str = ""
        self.last_modified: str = ""
        self.segments: list[Segment] = []
        self.status: str = "queued"
        self.error: str = ""
        self.speed: float = 0.0
        self.started_at: float | None = None
        self.completed_at: float | None = None
        self.final_path: str = ""
        self.created_at = now()

        self._paused = threading.Event()
        self._cancel = threading.Event()
        self._done = threading.Event()
        self._range_ignored = threading.Event()
        self._seg_lock = threading.RLock()
        self._work: queue.Queue[Segment | None] = queue.Queue()
        self._active_count = 0
        self._workers: list[threading.Thread] = []
        self._controller: threading.Thread | None = None
        self._monitor: threading.Thread | None = None
        self._speed_bytes = 0
        self._speed_lock = threading.Lock()
        self._last_notify = 0.0
        self._part_path = ""
        self._seg_dir = ""          # per-segment chunk files live here
        self._recover = recover
        self.error_code: str = ""
        self._responses: set = set()
        self._response_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # progress
    # ------------------------------------------------------------------ #
    @property
    def downloaded(self) -> int:
        return sum(s.downloaded for s in self.segments)

    @property
    def progress(self) -> float:
        if not self.total_size:
            return 0.0
        return min(1.0, sum(s.current - s.start for s in self.segments) / self.total_size)

    @property
    def eta(self) -> float:
        if not self.speed or not self.total_size:
            return float("inf")
        return max(0.0, (self.total_size - self.downloaded) / self.speed)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "url": self.url, "source_url": self.source_url,
            "filename": self.filename,
            "path": self.final_path, "size": self.total_size,
            "downloaded": self.downloaded,
            "progress": round(self.progress, 4),
            "speed": round(self.speed, 1), "eta": self.eta,
            "threads": self.thread_count, "ranges": self.support_range,
            "status": self.status, "error": self.error,
            "error_code": self.error_code,
            "started_at": self.started_at, "created_at": self.created_at,
            "queue": self.queue_name, "category": self.category,
            "speed_limit": self.speed_limit,
            "etag": self.etag, "last_modified": self.last_modified,
            "checksum_result": self.checksum_result,
            "segments": [s.to_dict() for s in self.segments],
        }

    # ------------------------------------------------------------------ #
    # HTTP helpers
    # ------------------------------------------------------------------ #
    def _request(self, range_header: str | None = None) -> urllib.request.Request:
        headers = dict(self.headers)
        # Ranges apply to encoded bytes; ask for the raw representation.
        headers.setdefault("Accept-Encoding", "identity")
        if range_header:
            headers["Range"] = range_header
            # XDM-style If-Range: if the file changed, the server replies with
            # the whole new representation (200) rather than a stale slice.
            validator = self.etag if not self.etag.startswith("W/") else self.last_modified
            if validator:
                headers["If-Range"] = validator
        return urllib.request.Request(self.url, headers=headers)

    def _ensure_referer(self) -> None:
        """Supply a parent-site Referer for CDN subdomains (hotlink protection).

        Many CDNs deny a direct request with 403 ``X-Edge-Auth-Status: denied``
        unless the Referer points at the site that issued the link.  When the
        browser extension captured the download it already supplied the real
        referer; for URLs added directly we derive ``https://<site>/`` from a
        subdomain such as ``vcdn.porndd.com``.
        """
        if any(key.lower() == "referer" for key in self.headers):
            return
        host = (urllib.parse.urlsplit(self.url).hostname or "").lower()
        try:
            ipaddress.ip_address(host)   # never derive a Referer for an IP host
            return
        except ValueError:
            pass
        labels = [part for part in host.split(".") if part]
        if len(labels) < 3:
            return
        suffix2 = ".".join(labels[-2:])
        count = 3 if suffix2 in _TWO_LABEL_SUFFIXES else 2
        site = ".".join(labels[-count:])
        self.headers["Referer"] = f"https://{site}/"

    def _probe(self, read_body: bool = True) -> Probe:
        """Probe with a 3 MiB ranged GET and keep those bytes as progress."""
        last_error: Exception | None = None
        for use_range in (True, False):
            try:
                request = self._request(f"bytes=0-{PROBE_LEN - 1}" if use_range else None)
                with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT) as response:
                    headers = response.headers
                    info = Probe(
                        size=0, ranges=False,
                        etag=headers.get("ETag", ""),
                        last_modified=headers.get("Last-Modified", ""),
                        final_url=response.geturl(),
                        content_type=headers.get("Content-Type", ""),
                        content_disposition=headers.get("Content-Disposition", ""),
                    )
                    content_range = headers.get("Content-Range", "")
                    status = getattr(response, "status", 200)
                    if use_range and status == 206 and "/" in content_range:
                        total = int(content_range.rsplit("/", 1)[-1])
                        if total > 0:
                            info.size, info.ranges = total, True
                    else:
                        length = headers.get("Content-Length", "")
                        info.size = int(length) if length.isdigit() else 0
                    # Read at most PROBE_LEN bytes: this both verifies the stream
                    # really delivers data and hands us a head start on the file.
                    info.head_bytes = response.read(PROBE_LEN if read_body else 1)
                    return info
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code in (404, 403, 410):
                    raise
                if use_range:
                    continue
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if use_range:
                    continue
        raise last_error or RuntimeError("could not probe URL")

    # ------------------------------------------------------------------ #
    # persistence helpers
    # ------------------------------------------------------------------ #
    def _persist_job(self, **extra) -> None:
        if not self.store:
            return
        fields = {
            "url": self.url, "effective_url": self.final_url,
            "source_url": self.source_url, "filename": self.filename, "dest_dir": self.dest_dir,
            "temp_path": self._part_path, "category": self.category,
            "queue_name": self.queue_name, "status": self.status,
            "total_size": self.total_size,
            "supports_ranges": int(self.support_range),
            "etag": self.etag, "last_modified": self.last_modified,
            "headers_json": encode_headers(self.headers),
            "max_connections": self.thread_count,
            "bytes_downloaded": self.downloaded, "error_message": self.error,
            "error_code": self.error_code,
        }
        fields.update(extra)
        if self.store.get_job(self.id):
            self.store.update_job(self.id, **fields)
        else:
            self.store.create_job({"id": self.id, **fields})

    def _persist_segments(self) -> None:
        if self.store:
            self.store.replace_segments(
                self.id, [s.to_dict() | {"current": s.current} for s in self.segments]
            )

    # ------------------------------------------------------------------ #
    # notifications / speed
    # ------------------------------------------------------------------ #
    def _notify(self, force: bool = False) -> None:
        current = time.monotonic()
        if not force and current - self._last_notify < 0.2:
            return
        self._last_notify = current
        if self.on_update:
            try:
                self.on_update(self)
            except Exception:
                pass

    def _record_speed(self, count: int) -> None:
        with self._speed_lock:
            self._speed_bytes += count

    def _monitor_loop(self) -> None:
        while not self._done.wait(0.5):
            with self._speed_lock:
                count = self._speed_bytes
                self._speed_bytes = 0
            if count > 0:
                instant = count / 0.5
                self.speed = 0.3 * instant + 0.7 * self._speed_ema
                self._speed_ema = self.speed
            else:
                # No bytes arrived: report zero so the UI holds its last value
                # instead of showing a decaying/ fluctuating estimate.
                self.speed = 0.0
            # Batch segment offsets off the hot read/write loop.
            if self._segments_dirty and \
                    time.time() - self._last_seg_checkpoint >= 2.0:
                self._persist_segments()
                self._segments_dirty = False
                self._last_seg_checkpoint = time.time()
            self._persist_job(status=self.status)
            self._notify()

    # ------------------------------------------------------------------ #
    # preparation
    # ------------------------------------------------------------------ #
    def _segment_path(self, segment: Segment) -> str:
        """IDM-style: each connection owns a chunk file inside a temp folder."""
        return os.path.join(self._seg_dir, f"seg_{segment.index:05d}.part")

    def prepare(self) -> None:
        os.makedirs(self.dest_dir, exist_ok=True)
        self._ensure_referer()
        probe = self._probe()
        self.total_size = probe.size
        self.support_range = probe.ranges
        self.final_url = probe.final_url
        self.content_type = probe.content_type
        self.etag = probe.etag
        self.last_modified = probe.last_modified

        self.filename = resolve_filename(
            content_disposition=probe.content_disposition,
            final_url=probe.final_url,
            original_url=self.url,
            content_type=probe.content_type,
            preferred=self.requested_filename,
            first_bytes=probe.head_bytes,
        )

        # Validator awareness: if the upstream file changed while paused,
        # start cleanly instead of stitching two versions together.
        saved = self.store.get_job(self.id) if self.store else self._recover
        changed = False
        if saved:
            old_etag, old_lm = saved.get("etag"), saved.get("last_modified")
            if (old_etag and self.etag and old_etag != self.etag) or \
               (old_lm and self.last_modified and old_lm != self.last_modified):
                changed = True
            if saved.get("total_size") and self.total_size and \
               saved["total_size"] != self.total_size:
                changed = True
        if changed:
            old_part = saved.get("temp_path") if saved else None
            for path in (old_part, (old_part + ".json") if old_part else None):
                try:
                    if path and os.path.exists(path):
                        os.remove(path)
                except Exception:
                    pass
            saved = None

        # Reuse persisted paths so recovered jobs continue the same file.
        saved_part = saved.get("temp_path") if saved else None
        if saved_part and saved_part.endswith(".part"):
            self.final_path = saved_part[:-5]
        else:
            self.final_path = unique_path(os.path.join(self.dest_dir, self.filename))
        self._part_path = self.final_path + ".part"      # merge target
        self._seg_dir = os.path.join(self.dest_dir, ".mydm-parts", self.id)
        os.makedirs(self._seg_dir, exist_ok=True)

        self._ensure_space()

        # Restore segments from SQLite; the chunk file's size is the
        # authoritative progress record (crash-safe without fsync ordering).
        restored: list[Segment] = []
        if saved:
            try:
                rows = self.store.list_segments(self.id) if self.store else []
                for i, row in enumerate(rows):
                    start, end = int(row["start_byte"]), int(row["end_byte"])
                    current = max(start, min(int(row["current_byte"]), end + 1))
                    chunk = self._segment_path(Segment(i, start, end))
                    if os.path.exists(chunk):
                        current = min(start + os.path.getsize(chunk), end + 1)
                    if current > end:
                        continue
                    restored.append(Segment(i, start, end, current=current,
                                            status="pending"))
            except Exception:
                restored = []
        if not restored:
            end = self.total_size - 1 if self.total_size > 0 else None
            if self.total_size and self.support_range and self.thread_count > 1:
                chunk = -(-self.total_size // self.thread_count)
                restored = [
                    Segment(i, i * chunk, min((i + 1) * chunk - 1, self.total_size - 1))
                    for i in range(self.thread_count)
                    if i * chunk < self.total_size
                ]
            else:
                restored = [Segment(0, 0, end if end is not None else 0)]
        fresh = not bool(saved)
        if fresh:
            for entry in os.listdir(self._seg_dir):
                try:
                    os.remove(os.path.join(self._seg_dir, entry))
                except Exception:
                    pass
        self.segments = restored

        # Single-stream downloads have no known end; mark it open-ended.
        if not self.support_range:
            for segment in self.segments:
                segment.end = max(segment.start, self.total_size - 1) if self.total_size else segment.start

        # Credit the 3 MiB fetched during the probe to the first chunk file.
        if probe.head_bytes and fresh and self.segments:
            head = probe.head_bytes[:self.total_size] if self.total_size else probe.head_bytes
            if head:
                first = self.segments[0]
                claimed = min(len(head), first.end - first.start + 1)
                with open(self._segment_path(first), "wb") as fh:
                    fh.write(head[:claimed])
                first.current = first.start + claimed
                first.downloaded = claimed
                self._record_speed(claimed)

        if self.speed_limit > 0:
            self.rate_limiter.set_job(self.id, self.speed_limit)
        self._persist_job(status="downloading")
        self._persist_segments()

    def _ensure_space(self) -> None:
        if not self.total_size:
            return
        try:
            free = shutil.disk_usage(self.dest_dir).free
            if free < self.total_size * 1.05:
                raise IOError(
                    f"not enough disk space ({format_size(free)} free, "
                    f"need {format_size(self.total_size)})"
                )
        except OSError:
            pass

    # ------------------------------------------------------------------ #
    # segmented workers
    # ------------------------------------------------------------------ #
    def _download_segment(self, segment: Segment) -> None:
        for attempt in range(3):
            # Do not open a new connection while paused.
            while self._paused.is_set() and not self._cancel.is_set():
                time.sleep(0.05)
            if self._cancel.is_set() or segment.status == "done":
                return
            start = segment.current
            if start > segment.end:
                segment.status = "done"
                return
            range_header = f"bytes={start}-{segment.end}"
            response = None
            try:
                response = urllib.request.urlopen(self._request(range_header),
                                                  timeout=READ_TIMEOUT)
                with self._response_lock:
                    self._responses.add(response)
                with response, open(self._segment_path(segment), "ab") as out:
                    status = getattr(response, "status", 200)
                    if status != 206:
                        if status == 416:
                            segment.status = "done"
                            return
                        # Server ignored Range -> fall back to one sequential stream.
                        segment.status = "done"
                        self._range_ignored.set()
                        return
                    # yt-dlp-style: validate the returned slice starts where asked.
                    content_range = response.headers.get("Content-Range", "")
                    match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+)", content_range)
                    if not match or int(match.group(1)) != start:
                        segment.error = f"misaligned 206 response: {content_range!r}"
                        segment.error_code = "PROTOCOL"
                        if attempt < 2:
                            time.sleep(self._backoff_delay(attempt))
                            continue
                        return
                    # Chunk files are written sequentially — no absolute seek.
                    while True:
                        if self._cancel.is_set() or self._paused.is_set():
                            return
                        limit = segment.end - segment.current + 1
                        if limit <= 0:
                            break
                        # Slight per-chunk jitter avoids per-chunk throttling patterns.
                        size = random.randint(int(CHUNK * 0.95), CHUNK)
                        block = response.read(min(size, limit))
                        if not block:
                            break
                        # Commit bytes already received before honouring pause;
                        # discarding them would re-download up to CHUNK per worker.
                        self.rate_limiter.acquire(self.id, len(block))
                        out.write(block)
                        segment.current += len(block)
                        segment.downloaded += len(block)
                        self._last_data_at = time.time()
                        self._record_speed(len(block))
                        if segment.downloaded >= segment.next_persist:
                            segment.next_persist += PERSIST_INTERVAL
                            self._segments_dirty = True
                        self._notify()
                        if self._paused.is_set() or self._cancel.is_set():
                            self._segments_dirty = True
                            return
                segment.status = "done"
                segment.error = ""
                self._persist_segments()
                self._notify(force=True)
                return
            except urllib.error.HTTPError as exc:
                if exc.code == 416:
                    segment.status = "done"
                    return
                segment.error = str(exc)
                if self._cancel.is_set() or self._paused.is_set():
                    return
                if exc.code in (403, 429, 503):
                    decision = self._classify_refusal()
                    segment.error_code = ("SERVER_BUSY" if decision == "busy"
                                          else "NEEDS_REFRESH")
                    if decision == "busy" and attempt < 2:
                        time.sleep(self._backoff_delay(attempt))
                        continue
                if attempt < 2:
                    delay = self._backoff_delay(attempt)
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    if retry_after:
                        try:
                            delay = max(delay, min(60.0, float(retry_after)))
                        except ValueError:
                            pass
                    time.sleep(delay)
                    continue
            except Exception as exc:  # noqa: BLE001
                segment.error = str(exc)
                if self._cancel.is_set() or self._paused.is_set():
                    return
                if attempt < 2:
                    time.sleep(self._backoff_delay(attempt))
                    continue
            finally:
                if response is not None:
                    with self._response_lock:
                        self._responses.discard(response)
            segment.status = "error"
            self.error = segment.error
            self._notify(force=True)

    def _split_largest(self) -> Segment | None:
        """Split the largest active span at its midpoint (blueprint 4.4)."""
        if self._paused.is_set() or self._cancel.is_set():
            return None
        if time.time() - self._resume_at < 3:
            return None   # let the restored worker pool settle first
        # XDM-style: revive failed chunks with a free slot before splitting.
        failed = [s for s in self.segments if s.status == "error" and s.retries < 3]
        for seg in failed:
            seg.status = "pending"
            seg.error = ""
            seg.retries += 1
            self._work.put(seg)
        if failed:
            self._persist_segments()
            return None
        with self._seg_lock:
            candidates = [s for s in self.segments
                          if s.status == "active" and s.remaining >= 2 * MIN_SPLIT_BYTES]
            if not candidates or self._active_count >= self.thread_count:
                return None
            largest = max(candidates, key=lambda s: s.remaining)
            midpoint = largest.current + largest.remaining // 2
            old_end = largest.end
            largest.end = midpoint
            remainder = Segment(
                index=max((s.index for s in self.segments), default=0) + 1,
                start=midpoint + 1, end=old_end, current=midpoint + 1,
            )
            stale = self._segment_path(remainder)
            try:
                if os.path.exists(stale):
                    os.remove(stale)
            except Exception:
                pass
            self.segments.append(remainder)
            self._persist_segments()
            self._notify(force=True)
            return remainder

    def _worker_loop(self) -> None:
        while not self._cancel.is_set():
            try:
                segment = self._work.get(timeout=0.2)
            except queue.Empty:
                with self._seg_lock:
                    if self._work.empty() and self._active_count == 0:
                        break
                continue
            if segment is None:
                self._work.task_done()
                break
            with self._seg_lock:
                segment.status = "active"
                segment.worker_id = threading.current_thread().name
                self._active_count += 1
            try:
                self._download_segment(segment)
            finally:
                with self._seg_lock:
                    self._active_count -= 1
                # A paused/interrupted segment must be picked up again on resume,
                # but wait here instead of re-queueing (which would trigger
                # repeated midpoint splits and DB churn while paused).
                while self._paused.is_set() and not self._cancel.is_set():
                    time.sleep(0.1)
                if segment.status != "done" and not self._cancel.is_set():
                    self._work.put(segment)
                self._work.task_done()
            remainder = self._split_largest()
            if remainder is not None:
                self._work.put(remainder)

    def _run_workers(self) -> None:
        self._workers = []
        for i in range(self.thread_count):
            worker = threading.Thread(target=self._worker_loop, daemon=True,
                                      name=f"mydm-{self.id[:6]}-{i}")
            worker.start()
            self._workers.append(worker)
        self._monitor = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor.start()
        for worker in self._workers:
            worker.join()
        self._done.set()
        if self._monitor:
            self._monitor.join(timeout=1)

    def _classify_refusal(self) -> str:
        """403/429 while peers still progress = server connection limit, not expiry."""
        others = sum(1 for s in self.segments if s.status == "active")
        recent = self._last_data_at > 0 and time.time() - self._last_data_at < 3
        reading = len(self._responses) > 1
        if (others > 0 and (reading or recent)) or (others == 0 and recent):
            return "busy"
        return "expired"

    @staticmethod
    def _backoff_delay(attempt: int) -> float:
        """Exponential backoff with full jitter (blueprint §4.3)."""
        return random.uniform(0, min(30.0, 0.5 * (2 ** attempt)))

    @staticmethod
    def _classify_error(exc: Exception) -> str:
        """Machine-readable reason codes (blueprint §4.5.1 / §5)."""
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code in (403, 410):
                return "NEEDS_REFRESH"   # expired or forbidden link
            if exc.code in (401, 407):
                return "AUTH_REQUIRED"
            if exc.code == 404:
                return "HTTP_FATAL"
            if exc.code == 416:
                return "RANGE_416"
            if exc.code == 429 or 500 <= exc.code < 600:
                return "HTTP_RETRYABLE"
        message = str(exc).lower()
        if "range" in message or "206" in message:
            return "RANGE_IGNORED"
        if "disk space" in message:
            return "DISK_SPACE"
        if "checksum" in message:
            return "CHECKSUM"
        return "ERROR"

    # ------------------------------------------------------------------ #
    # media (HLS / DASH) path
    # ------------------------------------------------------------------ #
    def set_media_progress(self, done: int, total: int) -> None:
        self.total_size = max(self.total_size, total)
        current = min(done, total)
        self.segments = [Segment(0, 0, max(0, total - 1),
                                 current=current, downloaded=current,
                                 status="downloading")]
        self._notify()

    def _run_media(self) -> None:
        from .media import download_media

        self.status = "downloading"
        self.started_at = now()
        if self.speed_limit > 0:
            self.rate_limiter.set_job(self.id, self.speed_limit)
        self._notify(force=True)
        result = download_media(self.url, self.dest_dir, self.headers,
                                self.thread_count, task=self)
        self.filename = result["filename"]
        self.final_path = result["path"]
        self.total_size = result["size"]
        self.segments = [Segment(0, 0, max(0, self.total_size - 1),
                                 current=self.total_size, downloaded=self.total_size,
                                 status="done")]
        self.category = "Video"
        self.status = "completed"
        self.completed_at = now()
        self.speed = 0.0
        self._persist_job(status="completed")

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    def run(self) -> None:
        self.error_code = ""
        try:
            if self.media or is_manifest_url(self.url):
                self._run_media()
                return
            self.prepare()
            self.status = "downloading"
            self.started_at = now()
            self._notify(force=True)

            for attempt in range(2):
                self._range_ignored.clear()
                self._work = queue.Queue()
                self._active_count = 0
                for segment in self.segments:
                    # Keep the 3 MiB probe credit (and any resumed watermark).
                    segment.status = "pending"
                    self._work.put(segment)
                self._persist_segments()
                self._run_workers()
                if self._cancel.is_set():
                    self.status = "canceled"
                    self._cleanup_partial()
                    return
                if not self._range_ignored.is_set():
                    break
                # Server ignored Range: restart as one sequential stream.
                self.support_range = False
                self.segments = [Segment(0, 0, self.total_size - 1
                                         if self.total_size else 0)]
                for entry in os.listdir(self._seg_dir):
                    try:
                        os.remove(os.path.join(self._seg_dir, entry))
                    except Exception:
                        pass
                self._persist_job(status="downloading", supports_ranges=0)

            failed = [s for s in self.segments if s.status != "done"]
            if failed:
                self.error_code = failed[0].error_code or self._classify_error(
                    IOError(failed[0].error))
                raise IOError(f"{len(failed)} segment(s) failed: {failed[0].error}")
            self._merge_segments()
            self._finalize()
            self.status = "completed"
            self.completed_at = now()
            self.speed = 0.0
            self._persist_job(status="completed")
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
            if not self.error_code:
                self.error_code = self._classify_error(exc)
            # IDM-style recovery: expired signed links are re-resolved from the
            # page they were captured from, then retried with the same segments.
            if (self.error_code in ("NEEDS_REFRESH", "AUTH_REQUIRED") and
                    self.source_url and not self._refresh_attempted):
                self._refresh_attempted = True
                new_url = self.refresh_from_source()
                if new_url:
                    self.status = "queued"
                    self._persist_job(status="queued")
                    self._notify(force=True)
                    self.run()      # retry in this same worker thread
                    return
            self.status = "error"
            self._persist_job(status="error")
        finally:
            self._done.set()
            self.rate_limiter.remove_job(self.id)
            self._notify(force=True)

    def _merge_segments(self) -> None:
        """Concatenate per-connection chunk files into one temporary file."""
        with open(self._part_path, "wb") as merged:
            for segment in sorted(self.segments, key=lambda s: s.start):
                expected = segment.end - segment.start + 1
                remaining = expected
                source = self._segment_path(segment)
                if not os.path.exists(source):
                    raise IOError(f"missing chunk file for segment {segment.index}")
                with open(source, "rb") as fh:
                    while remaining > 0:
                        data = fh.read(min(CHUNK, remaining))
                        if not data:
                            break
                        merged.write(data)
                        remaining -= len(data)
                if remaining:
                    raise IOError(f"segment {segment.index} is short by {remaining} bytes")

    def _finalize(self) -> None:
        if not os.path.exists(self._part_path):
            raise IOError("temporary file disappeared")
        if self.total_size and os.path.getsize(self._part_path) != self.total_size:
            raise IOError("final size mismatch")
        if self.checksum:
            algorithm = next(iter(self.checksum))
            digest = hashlib.new(algorithm)
            with open(self._part_path, "rb") as fh:
                for block in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(block)
            self.checksum_result = f"{algorithm}:{digest.hexdigest()}"
            if digest.hexdigest().lower() != str(self.checksum[algorithm]).lower():
                raise IOError(f"{algorithm} checksum mismatch")
        os.replace(self._part_path, self.final_path)

        if self.category_router:
            category, folder = self.category_router.route(
                self.filename, self.final_url or self.url,
                self.content_type, self.total_size,
            )
            self.category = category
            if folder and os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
                target = unique_path(os.path.join(folder, os.path.basename(self.final_path)))
                shutil.move(self.final_path, target)
                self.final_path = target
        try:
            with open(self.final_path + ".json", "w", encoding="utf-8") as fh:
                json.dump({"url": self.url, "final_url": self.final_url,
                           "etag": self.etag, "size": self.total_size}, fh)
        except Exception:
            pass
        shutil.rmtree(self._seg_dir, ignore_errors=True)

    def _cleanup_partial(self) -> None:
        for path in (self._part_path, self._part_path + ".json"):
            try:
                if path and os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
        if self._seg_dir:
            shutil.rmtree(self._seg_dir, ignore_errors=True)
        if self.store:
            self.store.delete_job(self.id)

    # public control --------------------------------------------------- #
    def start(self) -> None:
        if self.status in ("queued", "paused"):
            self._paused.clear()
            self.status = "downloading"
            if self._controller is None:
                self._controller = threading.Thread(target=self.run, daemon=True,
                                                    name=f"task-{self.id[:6]}")
                self._controller.start()
            else:
                self._notify(force=True)

    def pause(self) -> None:
        if self.status != "downloading":
            return
        # Phase 1: optimistic state transition first so the UI can react
        # immediately.  No DB work on this path.
        self._paused.set()
        self.rate_limiter.wake(self.id)
        self.status = "paused"
        self.speed = 0.0
        self._segments_dirty = True
        self._notify(force=True)
        # Phase 2: close sockets to unblock in-flight reads.  The checkpointer
        # persists the final offsets off this path.
        with self._response_lock:
            for response in list(self._responses):
                try:
                    response.close()
                except Exception:
                    pass
        self._persist_job(status="paused")

    def resume(self) -> None:
        if self.status == "paused":
            self._paused.clear()
            self._resume_at = time.time()
            workers_alive = any(worker.is_alive() for worker in self._workers)
            if workers_alive or (self._controller and self._controller.is_alive()):
                # Existing worker pool is parked in the pause wait — just wake
                # it.  Never spawn another pool of `thread_count` workers here.
                self.status = "downloading"
                self._persist_job(status="downloading")
                self._notify(force=True)
            else:
                self._controller = None
                self._done.clear()
                self.start()

    def cancel(self) -> None:
        self._cancel.set()
        self._paused.clear()
        if self.status in ("queued", "downloading", "paused"):
            self.status = "canceled"
        self._notify(force=True)

    def remove(self) -> None:
        self.cancel()
        self._cleanup_partial()
        if self.store:
            self.store.delete_job(self.id)

    def refresh_url(self, new_url: str, headers: dict | None = None) -> None:
        """Update a signed/expiring URL without losing downloaded segments."""
        self.url = new_url
        if headers:
            self.headers = normalize_headers(headers)
            self.headers.setdefault("User-Agent", DEFAULT_UA)
        self._persist_job()
        self._notify(force=True)

    def refresh_from_source(self, max_candidates: int = 6) -> str | None:
        """Revisit the captured web page and install a fresh working URL.

        Returns the new URL on success, ``None`` otherwise.  Segments and the
        ``.part`` file are preserved, so the download resumes from its offset.
        """
        if not self.source_url:
            return None
        headers = {"User-Agent": self.headers.get("User-Agent", DEFAULT_UA)}
        try:
            page = fetch_page(self.source_url, headers)
        except Exception:
            return None

        links = rank_links(discover_links(page, self.source_url), fingerprint(self.url))
        if not links:
            return None
        expected = fingerprint(self.url)
        old_url = self.url
        old_etag, old_lm, old_size = self.etag, self.last_modified, self.total_size
        best = None
        for candidate in links[:max_candidates]:
            url = candidate["url"]
            if url == self.url:
                continue
            self.url = url
            self.headers["Referer"] = self.source_url
            try:
                info = self._probe(read_body=False)
            except Exception:
                continue
            content_name = info.content_disposition or ""
            exact = bool(expected and (expected in content_name or
                                       fingerprint(url) == expected))
            size_ok = not (old_size and info.size and info.size != old_size)
            score = (0 if exact else 1, 0 if size_ok else 1,
                     candidate["quality"], url)
            if best is None or score < best[0]:
                best = (score, url, info)

        if best is None:
            self.url, self.etag, self.last_modified, self.total_size = (
                old_url, old_etag, old_lm, old_size,
            )
            return None

        _score, url, info = best
        self.url = url
        self.final_url = info.final_url
        self.etag, self.last_modified = info.etag, info.last_modified
        self.total_size = info.size or old_size
        self.error = ""
        self.error_code = ""
        self._refresh_attempted = True
        self._persist_job(status="queued")
        self._notify(force=True)
        return url


class DownloadEngine:
    """Queue + scheduler with a bounded pool and persistent state."""

    def __init__(
        self,
        dest_dir: str,
        threads: int = 8,
        max_concurrent: int = 3,
        on_update=None,
        state_path: str | None = None,
        global_speed_limit: float = 0.0,
        queue_limits: dict[str, int] | None = None,
    ):
        from .utils import APPDATA_DIR  # local import avoids circular import

        self.dest_dir = dest_dir
        self.threads = threads
        self.max_concurrent = max_concurrent
        self.on_update = on_update
        os.makedirs(dest_dir, exist_ok=True)
        state_path = state_path or os.path.join(APPDATA_DIR, "downloads.sqlite3")
        self.store = StateStore(state_path)
        self.store.mark_interrupted()
        self.rate_limiter = RateLimiter(global_speed_limit)
        self.category_router = CategoryRouter(dest_dir)
        self.queues: dict[str, int] = {"Default": max_concurrent}
        if queue_limits:
            self.queues.update(queue_limits)
        self.tasks: list[DownloadTask] = []
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._scheduler = threading.Thread(target=self._scheduler_loop,
                                           daemon=True, name="mydm-scheduler")
        self._scheduler.start()
        self._restore()

    def _restore(self) -> None:
        for row in self.store.list_jobs():
            task = DownloadTask(
                url=row["url"], dest_dir=row["dest_dir"] or self.dest_dir,
                filename=row["filename"], threads=row["max_connections"] or self.threads,
                headers=decode_headers(row["headers_json"]), on_update=self.on_update,
                store=self.store, rate_limiter=self.rate_limiter,
                category_router=self.category_router,
                queue_name=row["queue_name"] or "Default",
                category=row["category"] or "General", recover=row,
                source_url=row.get("source_url") or "",
            )
            task.id = row["id"]
            task.total_size = row["total_size"] or 0
            task.support_range = bool(row["supports_ranges"])
            task.final_url = row["effective_url"] or ""
            task.etag = row["etag"] or ""
            task.last_modified = row["last_modified"] or ""
            task.error_code = row.get("error_code") or ""
            task.filename = row["filename"]
            task.created_at = row["created_at"]
            task.status = "paused"   # never auto-resume a recovered job
            with self._lock:
                self.tasks.append(task)

    def _scheduler_loop(self) -> None:
        while not self._stop.wait(0.5):
            current = time.time()
            with self._lock:
                queued = [t for t in self.tasks if t.status == "queued"]
            for task in queued:
                if task.scheduled_start and task.scheduled_start > current:
                    continue
                if task.scheduled_end and task.scheduled_end < current:
                    task.status = "canceled"
                    continue
                limit = self.queues.get(task.queue_name, self.max_concurrent)
                active = sum(1 for t in self.tasks
                             if t.queue_name == task.queue_name and
                             t.status in ("downloading", "probing"))
                if active >= limit:
                    continue
                task.start()

    def add(
        self,
        url: str,
        filename: str | None = None,
        headers: dict | None = None,
        threads: int | None = None,
        dest_dir: str | None = None,
        *,
        queue_name: str = "Default",
        speed_limit: float = 0.0,
        scheduled_start: float | None = None,
        scheduled_end: float | None = None,
        category: str = "General",
        checksum: dict | None = None,
        media: bool = False,
        source_url: str | None = None,
    ) -> DownloadTask:
        task = DownloadTask(
            url=url, dest_dir=dest_dir or self.dest_dir,
            filename=filename, threads=threads or self.threads,
            headers=headers, on_update=self.on_update,
            store=self.store, rate_limiter=self.rate_limiter,
            category_router=self.category_router,
            queue_name=queue_name, speed_limit=speed_limit,
            scheduled_start=scheduled_start, scheduled_end=scheduled_end,
            category=category, checksum=checksum,
            media=media, source_url=source_url,
        )
        with self._lock:
            self.tasks.append(task)
        task._persist_job(status="queued")
        return task

    def get_task(self, task_id: str) -> DownloadTask | None:
        with self._lock:
            return next((t for t in self.tasks if t.id == task_id), None)

    def list_tasks(self) -> list[dict]:
        with self._lock:
            return [t.to_dict() for t in self.tasks]

    def control(self, task_id: str, action: str, **kwargs) -> bool:
        task = self.get_task(task_id)
        if not task:
            return False
        if action == "refresh_url" and "url" in kwargs:
            task.refresh_url(kwargs["url"], kwargs.get("headers"))
            return True
        if action == "speed" and "rate" in kwargs:
            task.speed_limit = float(kwargs["rate"])
            self.rate_limiter.set_job(task.id, task.speed_limit)
            return True
        if action == "refresh":
            return bool(task.refresh_from_source())
        {
            "pause": task.pause, "resume": task.resume,
            "cancel": task.cancel, "remove": task.remove,
        }.get(action, lambda: None)()
        if action == "remove":
            with self._lock:
                if task in self.tasks:
                    self.tasks.remove(task)
        return True

    def set_global_speed(self, rate: float) -> None:
        self.rate_limiter.set_global(rate)

    def create_queue(self, name: str, limit: int) -> None:
        self.queues[name] = max(1, int(limit))

    def shutdown(self) -> None:
        """Stop cleanly but keep every job resumable on the next launch."""
        self._stop.set()
        for task in self.tasks:
            if task.status == "downloading":
                task.pause()
            elif task.status == "queued":
                task.status = "paused"
            # Workers may still be parked; the in-memory segment watermarks
            # plus chunk files are enough to resume.  Persist current state
            # explicitly so a closed app never forgets its downloads.
            if task._segments_dirty:
                task._persist_segments()
                task._segments_dirty = False
            if task.status not in ("completed", "error", "canceled"):
                task._persist_job(status="paused")
        self.store.close()
```

### `core/linkrefresh.py`

```python
"""Re-resolve an expired download link by revisiting the page it came from.

IDM remembers the web page a download was captured from. When the signed link
expires (403/410), it reloads that page and extracts a fresh URL for the same
video.  This module implements that behavior generically:

  * discover media URLs in JS player variables, <video>/<source>/<a> tags and
    raw JSON/HTML;
  * fingerprint links by the token hash embedded in the signed URL;
  * prefer the variant whose fingerprint matches the expired link, so the same
    quality is resumed instead of silently switching resolution.
"""

from __future__ import annotations

import base64
import html as html_module
import os
import re
import urllib.parse
import urllib.request

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

MEDIA_HINT = re.compile(r"\.mp4|\.webm|\.mkv|\.m3u8|\.mpd|/get_file/|remote_control\.php", re.I)
JS_URL = re.compile(
    r"""(?P<key>video_alt_url2|video_alt_url|video_url|video_hd_url|download_url|file_url)"""
    r"""\s*[:=]\s*(['"])(?P<url>https?://.*?)\2""",
    re.I,
)
ATTR_URL = re.compile(
    r"""(?:src|href|data-video|data-url|data-file)\s*=\s*(['"])(https?://.*?)\1""", re.I,
)
BARE_URL = re.compile(r"https?://[^\s\"'<>\\)]+", re.I)

QUALITY_ORDER = {
    "video_url": 0,        # usually the default / 480p rendition
    "video_alt_url": 1,
    "video_alt_url2": 2,
    "video_hd_url": 3,
    "download_url": 4,
    "file_url": 5,
    "tag": 6,
    "bare": 7,
}


def _clean(value: str) -> str:
    value = html_module.unescape(value)
    value = value.replace("\\/", "/").replace("\\u0026", "&").replace("&amp;", "&")
    value = value.rstrip("',);")
    return value


def estimate_stream_sizes(manifest_url: str, headers: dict | None = None) -> list[dict]:
    """Estimate variant sizes from playlists without downloading segments.

    Returns ``[{url, label, size, kind}]`` where kind is EXACT, AVERAGE or PEAK,
    mirroring XDM's StreamSize model.
    """
    import urllib.parse
    from .media import fetch_text

    text, final = fetch_text(manifest_url, headers)
    sizes: list[dict] = []

    if "<MPD" in text[:500] or final.lower().endswith(".mpd"):
        duration = 0.0
        for match in re.finditer(r'<Period[^>]*duration="PT([\d.]+)S"', text):
            duration += float(match.group(1))
        if not duration:
            for match in re.finditer(r'<SegmentTimeline.*?</SegmentTimeline>', text, re.S):
                duration += sum(int(m.group(1)) for m in
                                re.finditer(r'd="(\d+)"', match.group(0))) / 1000
        for match in re.finditer(r'<Representation\b([^>]*)>(.*?)</Representation>', text, re.S):
            attrs = dict(re.findall(r'(\w+)="([^"]*)"', match.group(1)))
            bandwidth = int(attrs.get("bandwidth") or 0)
            base = re.findall(r'<BaseURL>([^<]+)</BaseURL>', match.group(2))
            if not bandwidth or not base:
                continue
            sizes.append({"url": urllib.parse.urljoin(final, base[0].strip()),
                          "label": f"{attrs.get('height', '')}p".strip() or f"{bandwidth // 1000}k",
                          "size": int(bandwidth / 8 * duration) if duration else 0,
                          "kind": "PEAK" if duration else "UNKNOWN"})
        return sizes

    # HLS
    variants = []
    for match in re.finditer(r'#EXT-X-STREAM-INF:([^\n]+)\n([^\n#][^\n]*)', text):
        attrs = dict(re.findall(r'([A-Z0-9-]+)=("?)([^",]+)\2', match.group(1)))
        variants.append((attrs, urllib.parse.urljoin(final, match.group(2).strip())))

    duration = 0.0
    exact = 0
    probe_url = variants[0][1] if variants else final
    if variants or "#EXTINF" in text:
        try:
            media, _ = fetch_text(probe_url, headers)
            duration = sum(float(m.group(1)) for m in
                           re.finditer(r'#EXTINF:([\d.]+)', media))
            for m in re.finditer(r'#EXT-X-BYTERANGE:(\d+)', media):
                exact += int(m.group(1))
        except Exception:
            pass

    if variants:
        for attrs, url in variants:
            bandwidth = int(attrs.get("AVERAGE-BANDWIDTH") or attrs.get("BANDWIDTH") or 0)
            res = attrs.get("RESOLUTION", "")
            label = f"{res.split('x')[-1]}p" if res else f"{bandwidth // 1000}k"
            if exact and len(variants) == 1:
                size, kind = exact, "EXACT"
            elif bandwidth and duration:
                size, kind = int(bandwidth / 8 * duration), (
                    "AVERAGE" if attrs.get("AVERAGE-BANDWIDTH") else "PEAK")
            else:
                size, kind = 0, "UNKNOWN"
            sizes.append({"url": url, "label": label, "size": size, "kind": kind})
    else:
        sizes.append({"url": final, "label": "media", "size": exact,
                      "kind": "EXACT" if exact else "UNKNOWN"})
    return sizes


def has_external_aes_key() -> bool:
    """An external AES key can be supplied without pycryptodome."""
    return bool(os.environ.get('MYDM_HLS_KEY'))


def decode_token(url: str) -> str:
    """Return the leading identity hash from an ``acctoken`` query value."""
    try:
        token = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("acctoken", [""])[0]
        if not token:
            return ""
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        return raw.decode("utf-8", "replace").split("|", 1)[0]
    except Exception:
        return ""


def fingerprint(url: str) -> str:
    """Stable identity for a signed link, used to match it after refresh."""
    token_hash = decode_token(url)
    if token_hash:
        return token_hash
    path = urllib.parse.urlsplit(url).path
    stem = path.rsplit("/", 1)[-1]
    stem = re.sub(r"\.(mp4|webm|mkv|m3u8|mpd).*$", "", stem, flags=re.I)
    return stem


def discover_links(html: str, base_url: str) -> list[dict]:
    """Extract candidate media URLs, ordered by likely relevance."""
    found: dict[str, dict] = {}

    def add(url: str, source: str, trusted: bool = False) -> None:
        url = _clean(url)
        if not url.startswith(("http://", "https://")):
            return
        # Player variables are explicitly video URLs, so trust them even when
        # the URL has no recognisable media extension.
        if not trusted and not MEDIA_HINT.search(url):
            return
        found.setdefault(url, {"url": url, "source": source,
                               "quality": QUALITY_ORDER.get(source, 9)})

    for match in JS_URL.finditer(html):
        add(match.group("url"), match.group("key").lower(), trusted=True)
    for match in ATTR_URL.finditer(html):
        add(match.group(2), "tag")
    for match in BARE_URL.finditer(html):
        add(match.group(0), "bare")

    links = sorted(found.values(), key=lambda item: (item["quality"], item["url"]))
    return links


def fetch_page(page_url: str, headers: dict | None = None, timeout: int = 20) -> str:
    request = urllib.request.Request(
        page_url, headers={"User-Agent": DEFAULT_UA, "Accept": "text/html", **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(4 * 1024 * 1024).decode("utf-8", "replace")


def rank_links(links: list[dict], expected_fingerprint: str = "") -> list[dict]:
    """Put the variant matching the expired link first."""
    if not expected_fingerprint:
        return list(links)
    return sorted(
        links,
        key=lambda item: (
            0 if fingerprint(item["url"]) == expected_fingerprint else 1,
            item["quality"],
            item["url"],
        ),
    )
```

### `core/media.py`

```python
"""HLS / DASH manifest parsing and parallel segment download with ffmpeg remux.

Implements the optional media layer from blueprint section 4.4 Phase 4:

  * master playlists -> highest-bandwidth variant
  * media playlists -> .ts / .m4s segment URLs (relative URLs resolved)
  * MPEG-DASH -> best Representation, SegmentList / SegmentTemplate expansion
  * parallel segment fetch with retries, AES-128 decrypt when pycryptodome is
    installed, ordered concatenation and optional ffmpeg remux to MP4
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

MANIFEST_RE = re.compile(r"\.(m3u8|mpd)(\?|#|$)", re.I)


def is_manifest_url(url: str) -> bool:
    return bool(MANIFEST_RE.search(url or ""))


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


# --------------------------------------------------------------------------- #
# fetching
# --------------------------------------------------------------------------- #
def fetch_text(url: str, headers: dict | None = None, timeout: int = 20) -> tuple[str, str]:
    request = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace"), response.geturl()


def fetch_bytes(url: str, headers: dict | None = None, timeout: int = 30) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": DEFAULT_UA, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


# --------------------------------------------------------------------------- #
# HLS
# --------------------------------------------------------------------------- #
def parse_m3u8(text: str, base_url: str) -> dict:
    """Return ``{type: 'master'|'media', variants|segments, keys, init}``."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    variants: list[dict] = []
    segments: list[str] = []
    keys: list[dict] = []
    init_segment: str | None = None
    pending_bandwidth = 0
    pending_resolution = ""

    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF:"):
            attrs = _attributes(line.split(":", 1)[1])
            pending_bandwidth = int(attrs.get("BANDWIDTH") or attrs.get("AVERAGE-BANDWIDTH") or 0)
            pending_resolution = attrs.get("RESOLUTION", "")
        elif line.startswith("#EXT-X-KEY:"):
            attrs = _attributes(line.split(":", 1)[1])
            if attrs.get("METHOD") == "AES-128" and attrs.get("URI"):
                keys.append({"uri": urllib.parse.urljoin(base_url, _unquote_attr(attrs["URI"])),
                             "iv": attrs.get("IV", "")})
        elif line.startswith("#EXT-X-MAP:"):
            attrs = _attributes(line.split(":", 1)[1])
            if attrs.get("URI"):
                init_segment = urllib.parse.urljoin(base_url, _unquote_attr(attrs["URI"]))
        elif line.startswith("#"):
            continue
        else:
            url = urllib.parse.urljoin(base_url, line)
            if pending_bandwidth or pending_resolution:
                variants.append({"url": url, "bandwidth": pending_bandwidth,
                                 "resolution": pending_resolution})
                pending_bandwidth, pending_resolution = 0, ""
            else:
                segments.append(url)

    if variants:
        variants.sort(key=lambda v: v["bandwidth"], reverse=True)
        return {"type": "master", "variants": variants}
    return {"type": "media", "segments": segments, "keys": keys, "init": init_segment}


def _attributes(raw: str) -> dict:
    result = {}
    for match in re.finditer(r'([A-Z0-9\-]+)=("[^"]*"|[^,]*)', raw):
        result[match.group(1)] = match.group(2).strip().strip('"')
    return result


def _unquote_attr(value: str) -> str:
    return value.strip('"').replace("&amp;", "&")


# --------------------------------------------------------------------------- #
# DASH
# --------------------------------------------------------------------------- #
def parse_mpd(text: str, base_url: str) -> list[str]:
    """Return segment URLs for the highest-bandwidth Representation."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid MPD: {exc}") from exc

    representations = [el for el in root.iter() if _local(el.tag) == "Representation"]
    if not representations:
        raise ValueError("MPD contains no Representation")
    best = max(representations,
               key=lambda r: int(r.attrib.get("bandwidth") or r.attrib.get("bandwidth") or 0))
    # Resolve BaseURL (relative to the manifest) and then SegmentURL media
    # relative to that base.
    base = base_url
    bases = [node.text.strip() for node in best.iter()
             if _local(node.tag) == "BaseURL" and node.text]
    if not bases:
        bases = [node.text.strip() for node in root.iter()
                 if _local(node.tag) == "BaseURL" and node.text
                 and node not in best.iter()]
    for value in bases:
        base = urllib.parse.urljoin(base, value)

    segments = []
    for node in best.iter():
        if _local(node.tag) == "SegmentURL" and node.attrib.get("media"):
            segments.append(urllib.parse.urljoin(base, node.attrib["media"]))
    if not segments:
        for node in root.iter():
            if _local(node.tag) == "SegmentURL" and node.attrib.get("media"):
                segments.append(urllib.parse.urljoin(base, node.attrib["media"]))
    if not segments:
        segments = _expand_segment_template(best, root, base_url)
    if not segments:
        raise ValueError("could not resolve DASH segment URLs")
    return segments


def _expand_segment_template(representation, root, base_url: str) -> list[str]:
    template = None
    for node in list(representation.iter()) + list(root.iter()):
        if _local(node.tag) == "SegmentTemplate" and node.attrib.get("media"):
            template = node.attrib
            break
    if not template:
        return []
    media = template["media"]
    timescale = int(template.get("timescale") or 1)
    duration = int(template.get("duration") or 0)
    start = int(template.get("startNumber") or 1)

    count = 0
    timeline = [n for n in root.iter() if _local(n.tag) == "SegmentTimeline"]
    if timeline:
        for entry in timeline[0]:
            count += int(entry.attrib.get("r") or 0) + 1
    if not count and duration:
        period = [n for n in root.iter() if _local(n.tag) == "Period"]
        span = 0
        if period:
            span = float(period[0].attrib.get("duration") or 0)
        if not span:
            for node in root.iter():
                if _local(node.tag) in ("S", "SegmentTimeline"):
                    span += duration / timescale
        count = max(1, int(span * timescale / duration)) if duration else 0

    urls = []
    for number in range(start, start + count):
        rendered = media.replace("$Number$", str(number)).replace("$Bandwidth$",
                        representation.attrib.get("bandwidth", ""))
        rendered = re.sub(r"\$Number%0\d+d\$", lambda m: format(number, m.group(0)[8:-1]), rendered)
        urls.append(urllib.parse.urljoin(base_url, rendered))
    return urls


# --------------------------------------------------------------------------- #
# download + assembly
# --------------------------------------------------------------------------- #
def download_media(
    url: str,
    dest_dir: str,
    headers: dict | None = None,
    threads: int = 8,
    *,
    task=None,
    ffmpeg: str | None = None,
) -> dict:
    """Download a manifest stream; return ``{path, filename, size, kind}``."""
    text, final_url = fetch_text(url, headers)
    headers = headers or {}
    if final_url.lower().endswith(".mpd") or text.lstrip().startswith("<?xml") or "<MPD" in text[:400]:
        kind = "dash"
        segments = parse_mpd(text, final_url)
        init_segment = None
        keys: list[dict] = []
    else:
        kind = "hls"
        playlist = parse_m3u8(text, final_url)
        if playlist["type"] == "master":
            chosen = playlist["variants"][0]["url"]
            text, final_url = fetch_text(chosen, headers)
            playlist = parse_m3u8(text, final_url)
        segments = playlist["segments"]
        init_segment = playlist["init"]
        keys = playlist["keys"]

    # yt-dlp-style DRM refusal: never attempt to bypass Widevine/PlayReady/FairPlay.
    drm_patterns = (
        r'skd://', r'com\.apple\.streamingkeydelivery',
        r'com\.microsoft\.playready', r'urn:uuid:edef8ba9',
        r'#EXT-X-KEY:METHOD=(?!NONE|AES-128)',
    )
    if any(re.search(pattern, text, re.I) for pattern in drm_patterns):
        raise ValueError("This stream is DRM-protected and cannot be downloaded.")

    if not segments:
        raise ValueError("manifest contains no media segments")
    if keys:
        _assert_decryptor()

    os.makedirs(dest_dir, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="mydm-media-", dir=dest_dir)
    counter = {"done": 0}
    counter_lock = threading.Lock()

    def grab(index: int, segment_url: str) -> str:
        target = os.path.join(workdir, f"seg_{index:06d}")
        last_error = None
        for attempt in range(3):
            try:
                data = fetch_bytes(segment_url, headers)
                if keys:
                    data = _decrypt(data, keys[-1], segment_url, headers)
                with open(target, "wb") as fh:
                    fh.write(data)
                with counter_lock:
                    counter["done"] += 1
                    if task:
                        task.set_media_progress(counter["done"], len(segments) + bool(init_segment))
                return target
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        raise IOError(f"segment {index} failed: {last_error}")

    paths: list[str | None] = [None] * len(segments)
    failures: list[int] = []
    with ThreadPoolExecutor(max_workers=max(1, threads)) as pool:
        futures = {pool.submit(grab, i, segment_url): i
                   for i, segment_url in enumerate(segments)}
        for future in as_completed(futures):
            index = futures[future]
            try:
                paths[index] = future.result()
            except Exception as exc:  # noqa: BLE001
                failures.append(index)
                print(f"media segment {index} failed: {exc}")
    if failures and not os.environ.get('MYDM_SKIP_UNAVAILABLE'):
        raise IOError(f"{len(failures)} media segment(s) failed: {failures[:8]}")

    base_name = os.path.basename(urllib.parse.urlparse(final_url).path) or "stream"
    container = ".mp4" if kind == "dash" or (init_segment and "m4s" in segments[0]) else ".ts"
    stem = os.path.splitext(base_name)[0] or "stream"
    merged = os.path.join(dest_dir, stem + container)
    with open(merged, "wb") as out:
        if init_segment:
            out.write(fetch_bytes(init_segment, headers))
        for path in paths:
            if path:
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, out)

    ffmpeg = ffmpeg or shutil.which("ffmpeg")
    if ffmpeg and container == ".ts":
        mp4 = os.path.join(dest_dir, stem + ".mp4")
        try:
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", merged,
                            "-c", "copy", "-bsf:a", "aac_adtstoasc", mp4],
                           check=True, timeout=600)
            os.remove(merged)
            merged = mp4
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            pass  # keep the .ts file if remuxing is unavailable

    shutil.rmtree(workdir, ignore_errors=True)
    return {
        "path": merged, "filename": os.path.basename(merged),
        "size": os.path.getsize(merged), "kind": kind,
    }


def _assert_decryptor() -> None:
    from .linkrefresh import has_external_aes_key
    if has_external_aes_key():
        return   # key supplied via MYDM_HLS_KEY — no local decryptor needed
    try:
        from Crypto.Cipher import AES  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "This HLS stream is AES-128 encrypted. Install pycryptodome "
            "(pip install pycryptodome), or supply MYDM_HLS_KEY / MYDM_HLS_IV "
            "(hex) to use an external key. Native decryption is not built in."
        ) from exc


def _decrypt(data: bytes, key_info: dict, segment_url: str, headers: dict) -> bytes:
    import os

    from Crypto.Cipher import AES

    external_key = os.environ.get('MYDM_HLS_KEY')
    if external_key:
        key = bytes.fromhex(external_key.replace('0x', ''))
    else:
        key = fetch_bytes(key_info["uri"], headers)
    external_iv = os.environ.get('MYDM_HLS_IV')
    if key_info.get("iv") or external_iv:
        iv = bytes.fromhex((external_iv or key_info["iv"]).replace("0x", ""))
    else:
        # HLS defaults to the media sequence number as a 128-bit big-endian IV.
        sequence = int(re.search(r"(\d+)", os.path.basename(segment_url)).group(1)) \
            if re.search(r"(\d+)", os.path.basename(segment_url)) else 0
        iv = sequence.to_bytes(16, "big")
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return cipher.decrypt(data)
```

### `core/ratelimit.py`

```python
"""Thread-safe token-bucket rate limiter (global + per-job caps)."""

from __future__ import annotations

import threading
import time

MAX_BURST = 8 * 1024 * 1024  # don't allow more than 8 MB of instantaneous burst


class TokenBucket:
    """A classic token bucket. ``rate <= 0`` means unlimited."""

    def __init__(self, rate: float = 0.0):
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.rate = 0.0
        self.capacity = 1.0
        self.tokens = 1.0
        self.last = time.monotonic()
        self.set_rate(rate)

    def set_rate(self, rate: float) -> None:
        with self._lock:
            self.rate = max(0.0, float(rate or 0))
            self.capacity = min(MAX_BURST, max(1.0, self.rate))
            self.tokens = min(self.tokens, self.capacity)
            self.last = time.monotonic()

    def acquire(self, amount: int) -> None:
        if amount <= 0:
            return
        while True:
            with self._lock:
                if self.rate <= 0:
                    return
                current = time.monotonic()
                self.tokens = min(
                    self.capacity,
                    self.tokens + (current - self.last) * self.rate,
                )
                self.last = current
                if self.tokens >= amount:
                    self.tokens -= amount
                    return
                wait = (amount - self.tokens) / self.rate
            # Interruptible wait (XDM SpeedLimiter style): pause wakes it at once.
            self._wake.wait(min(wait, 0.05))
            self._wake.clear()

    def wake(self) -> None:
        self._wake.set()


class RateLimiter:
    """Shared limiter: honours both the per-job cap and the global cap."""

    def __init__(self, global_rate: float = 0.0):
        self.global_bucket = TokenBucket(global_rate)
        self._job_buckets: dict[str, TokenBucket] = {}
        self._lock = threading.RLock()

    def set_global(self, rate: float) -> None:
        self.global_bucket.set_rate(rate)

    def set_job(self, job_id: str, rate: float) -> None:
        with self._lock:
            bucket = self._job_buckets.get(job_id)
            if bucket is None:
                bucket = TokenBucket(rate)
                self._job_buckets[job_id] = bucket
            else:
                bucket.set_rate(rate)

    def remove_job(self, job_id: str) -> None:
        with self._lock:
            self._job_buckets.pop(job_id, None)

    def wake(self, job_id: str | None = None) -> None:
        self.global_bucket.wake()
        if job_id:
            with self._lock:
                bucket = self._job_buckets.get(job_id)
            if bucket:
                bucket.wake()

    def acquire(self, job_id: str, amount: int) -> None:
        with self._lock:
            bucket = self._job_buckets.get(job_id)
        if bucket is not None:
            bucket.acquire(amount)
        self.global_bucket.acquire(amount)
```

### `core/state.py`

```python
"""SQLite-backed persistent job/segment state (WAL mode).

Implements the data model from blueprint section 4.3.  All access is guarded
by a single lock so the engine's worker threads and the UI can share one
connection safely.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA temp_store = MEMORY;
PRAGMA cache_size = -65536;
PRAGMA mmap_size = 268435456;
PRAGMA wal_autocheckpoint = 1000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    effective_url TEXT,
    source_url TEXT,
    filename TEXT NOT NULL,
    dest_dir TEXT NOT NULL,
    temp_path TEXT NOT NULL,
    category TEXT DEFAULT 'General',
    queue_name TEXT DEFAULT 'Default',
    status TEXT NOT NULL,
    total_size INTEGER,
    supports_ranges INTEGER DEFAULT 0,
    etag TEXT,
    last_modified TEXT,
    headers_json TEXT,
    max_connections INTEGER DEFAULT 8,
    bytes_downloaded INTEGER DEFAULT 0,
    error_message TEXT,
    error_code TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    download_id TEXT NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
    start_byte INTEGER NOT NULL,
    end_byte INTEGER NOT NULL,
    current_byte INTEGER NOT NULL,
    status TEXT NOT NULL,
    worker_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_segments_download ON segments(download_id, status);
CREATE INDEX IF NOT EXISTS idx_downloads_queue_status ON downloads(queue_name, status);
"""

JOB_COLUMNS = {
    "url", "effective_url", "source_url", "filename", "dest_dir", "temp_path", "category",
    "queue_name", "status", "total_size", "supports_ranges", "etag",
    "last_modified", "headers_json", "max_connections", "bytes_downloaded",
    "error_message", "error_code", "created_at", "updated_at",
}


class StateStore:
    """Small thread-safe wrapper around SQLite for download state."""

    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            # Additive migration for databases created by earlier versions.
            for column in ("error_code", "source_url"):
                try:
                    self._conn.execute(f"ALTER TABLE downloads ADD COLUMN {column} TEXT")
                    self._conn.commit()
                except sqlite3.OperationalError:
                    pass

    # ------------------------------------------------------------------ #
    def create_job(self, job: dict) -> None:
        if self._closed:
            return
        values = dict(job)
        values.setdefault("created_at", time.time())
        values.setdefault("updated_at", values["created_at"])
        cols = ["id"] + [c for c in JOB_COLUMNS if c in values]
        placeholders = ",".join("?" for _ in cols)
        with self._lock:
            self._conn.execute(
                f"INSERT OR REPLACE INTO downloads ({','.join(cols)}) VALUES ({placeholders})",
                [values[c] for c in cols],
            )
            self._conn.commit()

    def get_job(self, job_id: str) -> dict | None:
        if self._closed:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM downloads WHERE id = ?", (job_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_job(self, job_id: str, **fields) -> None:
        if self._closed:
            return
        updates = {k: v for k, v in fields.items() if k in JOB_COLUMNS}
        if not updates:
            return
        updates["updated_at"] = time.time()
        assignments = ",".join(f"{k} = ?" for k in updates)
        with self._lock:
            self._conn.execute(
                f"UPDATE downloads SET {assignments} WHERE id = ?",
                [*updates.values(), job_id],
            )
            self._conn.commit()

    def list_jobs(self, status: str | None = None, queue: str | None = None) -> list[dict]:
        if self._closed:
            return []
        query = "SELECT * FROM downloads"
        clauses, params = [], []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if queue:
            clauses.append("queue_name = ?")
            params.append(queue)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at"
        with self._lock:
            return [dict(r) for r in self._conn.execute(query, params).fetchall()]

    def delete_job(self, job_id: str) -> None:
        if self._closed:
            return
        with self._lock:
            self._conn.execute("DELETE FROM downloads WHERE id = ?", (job_id,))
            self._conn.commit()

    def mark_interrupted(self) -> None:
        """On startup, mark jobs that were mid-flight as paused for recovery."""
        if self._closed:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE downloads SET status = 'paused' "
                "WHERE status IN ('downloading','probing','queued')"
            )
            self._conn.execute(
                "UPDATE segments SET status = 'pending' WHERE status = 'active'"
            )
            self._conn.commit()

    # segments -------------------------------------------------------- #
    def replace_segments(self, job_id: str, segments: list[dict]) -> None:
        if self._closed:
            return
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE download_id = ?", (job_id,))
            self._conn.executemany(
                "INSERT INTO segments "
                "(download_id,start_byte,end_byte,current_byte,status,worker_id) "
                "VALUES (?,?,?,?,?,?)",
                [
                    (job_id, s["start"], s["end"], s.get("current", s["start"]),
                     s.get("status", "pending"), s.get("worker_id"))
                    for s in segments
                ],
            )
            self._conn.commit()

    def upsert_segment(self, job_id: str, segment: dict) -> None:
        if self._closed:
            return
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM segments WHERE download_id = ? AND start_byte = ? "
                "AND end_byte = ? ORDER BY id LIMIT 1",
                (job_id, segment["start"], segment["end"]),
            ).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE segments SET current_byte = ?, status = ?, worker_id = ? "
                    "WHERE id = ?",
                    (segment.get("current", segment["start"]),
                     segment.get("status", "pending"), segment.get("worker_id"),
                     existing["id"]),
                )
            else:
                self._conn.execute(
                    "INSERT INTO segments "
                    "(download_id,start_byte,end_byte,current_byte,status,worker_id) "
                    "VALUES (?,?,?,?,?,?)",
                    (job_id, segment["start"], segment["end"],
                     segment.get("current", segment["start"]),
                     segment.get("status", "pending"), segment.get("worker_id")),
                )
            self._conn.commit()

    def split_segment(self, job_id: str, old_start: int, new_end: int,
                      remainder_start: int, remainder_end: int) -> None:
        """Shrink a segment's end and insert the split-off remainder."""
        if self._closed:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE segments SET end_byte = ? "
                "WHERE download_id = ? AND start_byte = ?",
                (new_end, job_id, old_start),
            )
            self._conn.execute(
                "INSERT INTO segments "
                "(download_id,start_byte,end_byte,current_byte,status) "
                "VALUES (?,?,?,?,'pending')",
                (job_id, remainder_start, remainder_end, remainder_start),
            )
            self._conn.commit()

    def list_segments(self, job_id: str) -> list[dict]:
        if self._closed:
            return []
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM segments WHERE download_id = ? ORDER BY start_byte",
                (job_id,),
            ).fetchall()]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()


def encode_headers(headers: dict) -> str:
    return json.dumps(headers or {})


def decode_headers(raw: str | None) -> dict:
    try:
        return json.loads(raw or "{}")
    except Exception:
        return {}
```

### `core/utils.py`

```python
"""Filesystem, HTTP and filename-resolution helpers.

The resolver implements the precedence pipeline from the blueprint (section 3):

    Content-Disposition filename*  (RFC 5987/8187)
      > Content-Disposition filename
      > final redirected URL path
      > original URL path
      > fallback stem + Content-Type extension

followed by traversal stripping, Windows-safe sanitisation, reserved-name
guards and duplicate-file numbering (including multi-part extensions such as
``.tar.gz``).
"""

from __future__ import annotations

import mimetypes
import os
import re
import time
import unicodedata
from email.header import decode_header, make_header
from email.message import Message
from urllib.parse import unquote, unquote_to_bytes, urlparse

APPDATA_DIR = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")), "MyDM"
)

# Illegal NTFS characters, control characters, and Unicode bidi overrides
# (U+202A-U+202E, U+2066-U+2069) that can disguise a file's real extension.
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]')
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$")
_KNOWN_EXT = re.compile(r"(\.(?:tar\.(?:gz|bz2|xz|zst)|(?:tar|zip|rar|7z)))$", re.I)

CONTENT_TYPE_EXTENSIONS = {
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
    "application/gzip": ".gz",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "text/html": ".html",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
    "audio/wav": ".wav",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/quicktime": ".mov",
    "application/octet-stream": ".bin",
}


# --------------------------------------------------------------------------- #
# basic helpers (kept for backwards compatibility)
# --------------------------------------------------------------------------- #
def safe_filename(name: str, max_len: int = 180) -> str:
    """Sanitise a server-supplied name into a safe Windows filename."""
    name = unquote(str(name))
    name = unicodedata.normalize("NFKC", name)
    name = name.replace("\\", "/")
    name = name.rsplit("/", 1)[-1]           # strip any path traversal
    if name in (".", ".."):
        name = ""
    name = _BAD_CHARS.sub("_", name)
    name = re.sub(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", r"_\1", name)
    name = name.strip(" .")
    name = re.sub(r"\s+", " ", name)
    return name[:max_len] or "download"


def filename_from_url(url: str) -> str:
    path = urlparse(url).path
    base = os.path.basename(path.rstrip("/"))
    return safe_filename(base) if base else "download"


def filename_from_content_disposition(header: str | None) -> str | None:
    """Parse Content-Disposition with proper filename* charset decoding."""
    if not header:
        return None
    message = Message()
    message["content-disposition"] = header
    params: dict[str, str] = {}
    for key, value in message.get_params(header="content-disposition")[1:]:
        if isinstance(value, (tuple, list)):
            # email.message already decoded filename* into (charset, lang, value)
            params[key + "*"] = "'".join(str(p) for p in value)
            params[key] = str(value[-1])
        else:
            params[key] = str(value)

    extended = params.get("filename*")
    if extended and "%" in extended:
        decoded = _decode_extended(extended)
        if decoded:
            return safe_filename(decoded)
    filename = params.get("filename")
    if filename:
        # email.message has already decoded filename* into this key when present.
        decoded = unquote(filename) if "%" in filename else _decode_legacy(filename)
        if decoded:
            return safe_filename(decoded)
    return None


def _decode_extended(value: str) -> str | None:
    """Decode ``charset'language'percent-encoded`` (RFC 5987/8187)."""
    parts = value.split("'", 2)
    if len(parts) != 3:
        return None
    charset, _language, encoded = parts
    if "%" not in encoded:
        return encoded
    try:
        return unquote_to_bytes(encoded).decode(charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):
        try:
            return unquote(encoded)
        except Exception:
            return None


def sniff_extension(first_bytes: bytes | None) -> str:
    """Infer an extension from magic bytes (expanded blueprint §3.3)."""
    if not first_bytes:
        return ""
    signatures = (
        (b"%PDF-", ".pdf"), (b"PK\x03\x04", ".zip"), (b"\x1f\x8b", ".gz"),
        (b"7z\xbc\xaf\x27\x1c", ".7z"), (b"Rar!\x1a\x07", ".rar"),
        (b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"),
        (b"GIF87a", ".gif"), (b"GIF89a", ".gif"), (b"MZ", ".exe"),
        (b"#EXTM3U", ".m3u8"), (b"ID3", ".mp3"), (b"OggS", ".ogg"),
        (b"fLaC", ".flac"),
    )
    for signature, extension in signatures:
        if first_bytes.startswith(signature):
            return extension
    if len(first_bytes) >= 12 and first_bytes[4:8] == b"ftyp":
        return ".mp4"
    if first_bytes[:4] == b"RIFF" and first_bytes[8:12] == b"WAVE":
        return ".wav"
    return ""


def _decode_legacy(value: str) -> str:
    """Unquote a quoted-string; repair RFC 2047 and mojibake/percent encoding."""
    value = value.strip()
    if "=?" in value and "?=" in value:
        try:
            value = str(make_header(decode_header(value)))
        except Exception:
            pass
    if len(value) >= 2 and value[0] == value[-1] == '"':
        inner = value[1:-1]
        buffer = []
        escaped = False
        for char in inner:
            if escaped:
                buffer.append(char)
                escaped = False
            elif char == "\\":
                escaped = True
            else:
                buffer.append(char)
        value = "".join(buffer)
    if any(ord(c) > 127 for c in value):
        try:
            return value.encode("latin-1").decode("utf-8")
        except (UnicodeError, LookupError):
            return value
    return value


def content_type_extension(content_type: str | None) -> str:
    """Map a Content-Type header to a file extension (no extension if unknown)."""
    if not content_type:
        return ""
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in CONTENT_TYPE_EXTENSIONS:
        return CONTENT_TYPE_EXTENSIONS[mime]
    guessed = mimetypes.guess_extension(mime) or ""
    return "" if guessed == ".py" else guessed


def resolve_filename(
    *,
    content_disposition: str | None = None,
    final_url: str | None = None,
    original_url: str | None = None,
    content_type: str | None = None,
    preferred: str | None = None,
    first_bytes: bytes | None = None,
) -> str:
    """Resolve the best filename using the blueprint's precedence pipeline."""
    if preferred:
        return safe_filename(preferred)

    name = filename_from_content_disposition(content_disposition)
    if not name and final_url:
        path = urlparse(final_url).path.rstrip("/")
        base = os.path.basename(path)
        if base:
            name = safe_filename(unquote(base))
    if not name and original_url:
        path = urlparse(original_url).path.rstrip("/")
        base = os.path.basename(path)
        if base:
            name = safe_filename(unquote(base))
    if not name:
        name = "download"

    if not _has_extension(name):
        extension = content_type_extension(content_type) or sniff_extension(first_bytes)
        if extension:
            name += extension
    if _RESERVED.match(name.split(".", 1)[0]):
        name = "_" + name
    return safe_filename(name)


def _has_extension(name: str) -> bool:
    base = os.path.basename(name)
    return "." in base[1:] or base.lower().endswith((".tar.gz", ".tar.bz2", ".tar.xz"))


def split_extension(name: str) -> tuple[str, str]:
    """Split before multi-part extensions: ``a.tar.gz`` -> ('a', '.tar.gz')."""
    match = _KNOWN_EXT.search(name)
    if match:
        return name[:match.start()], match.group(1)
    root, ext = os.path.splitext(name)
    return root, ext


def unique_path(path: str, known_paths: set[str] | None = None) -> str:
    """Insert `` (1)``, `` (2)`` ... before the extension until the path is free."""
    known = known_paths or set()
    if not os.path.exists(path) and path not in known:
        return path
    root, ext = split_extension(path)
    i = 1
    while True:
        candidate = f"{root} ({i}){ext}"
        if not os.path.exists(candidate) and candidate not in known:
            return candidate
        i += 1


def format_size(n: float | int | None) -> str:
    if not n or n < 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    i = 0
    value = float(n)
    while value >= 1024 and i < len(units) - 1:
        value /= 1024
        i += 1
    return f"{value:.0f} {units[i]}" if i == 0 else f"{value:.2f} {units[i]}"


def format_speed(n: float) -> str:
    return format_size(n) + "/s"


def format_eta(seconds: float) -> str:
    """Human-readable estimate, e.g. ``3 min 27 sec``. Never a dash."""
    if seconds is None or seconds == float("inf") or seconds < 0:
        return "0 sec"
    seconds = int(seconds)
    if seconds <= 0:
        return "0 sec"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h} h")
    if m:
        parts.append(f"{m} min")
    if s or not parts:
        parts.append(f"{s} sec")
    return " ".join(parts)


def now() -> float:
    return time.time()


def normalize_headers(headers: dict | None) -> dict:
    out = {}
    for key, value in (headers or {}).items():
        if isinstance(key, str) and isinstance(value, (str, int, float)):
            out[key] = str(value)
    return out
```

### `extension/background.js`

```javascript
/* MyDM MV3 service worker.
 *
 * Responsibilities (mirroring IDM's integration module):
 *  - capture browser downloads and hand them to the desktop app
 *  - receive media URLs detected by content.js and enqueue them
 *  - talk to the desktop app over a native messaging host, with a fallback
 *    to the app's local HTTP IPC endpoint
 */

const HOST_NAME = 'com.mydm.host';
const DEFAULT_APP_URL = 'http://127.0.0.1:20260';

let nativePort = null;
let nativeEnabled = true;      // disabled after a failed connect attempt
let nextId = 1;
const pending = new Map();

chrome.runtime.onInstalled.addListener(() => {
  chrome.storage.local.set({
    appUrl: DEFAULT_APP_URL,
    captureDownloads: true,
    detectMedia: true
  });
});

/* ------------------------------------------------------------------ */
/* transport                                                           */
/* ------------------------------------------------------------------ */

function connectNative() {
  if (!nativeEnabled) return null;
  if (nativePort) return nativePort;
  try {
    nativePort = chrome.runtime.connectNative(HOST_NAME);
    nativePort.onMessage.addListener((msg) => {
      const resolve = pending.get(msg && msg.id);
      if (resolve) { pending.delete(msg.id); resolve(msg); }
    });
    nativePort.onDisconnect.addListener(() => {
      pending.forEach((resolve) => resolve({ ok: false, error: 'native disconnected' }));
      pending.clear();
      nativePort = null;
      void chrome.runtime.lastError;
    });
    return nativePort;
  } catch (e) {
    nativeEnabled = false;
    return null;
  }
}

async function httpPost(path, body) {
  const { appUrl } = await chrome.storage.local.get({ appUrl: DEFAULT_APP_URL });
  try {
    const response = await fetch((appUrl || DEFAULT_APP_URL) + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    if (!response.ok) return { ok: false, error: 'HTTP ' + response.status };
    return await response.json();
  } catch (e) {
    return { ok: false, error: String(e && e.message || e) };
  }
}

async function postToApp(path, payload) {
  // Prefer native messaging (the same path IDM uses); fall back to local HTTP.
  const port = connectNative();
  if (port) {
    const result = await new Promise((resolve) => {
      const id = nextId++;
      const timer = setTimeout(() => {
        pending.delete(id);
        resolve({ ok: false, error: 'native timeout' });
      }, 6000);
      pending.set(id, (msg) => { clearTimeout(timer); resolve(msg); });
      try {
        port.postMessage({ id, ...payload });
      } catch (e) {
        clearTimeout(timer);
        pending.delete(id);
        resolve({ ok: false, error: String(e) });
      }
    });
    if (result && result.ok) return result;
  }
  return httpPost(path, payload);
}

async function sendToApp(payload) {
  return postToApp('/enqueue', payload);
}

async function pingApp() {
  const { appUrl } = await chrome.storage.local.get({ appUrl: DEFAULT_APP_URL });
  try {
    const r = await fetch((appUrl || DEFAULT_APP_URL) + '/ping', { cache: 'no-store' });
    return { ok: r.ok, appUrl: appUrl || DEFAULT_APP_URL };
  } catch (e) {
    return { ok: false, appUrl: appUrl || DEFAULT_APP_URL };
  }
}

/* ------------------------------------------------------------------ */
/* helpers                                                             */
/* ------------------------------------------------------------------ */

async function cookieHeader(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join('; ');
  } catch (e) {
    return '';
  }
}

function cleanFileName(name) {
  return String(name || '')
    .replace(/[<>:"\\|?*\x00-\x1f]/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 140);
}

function guessExtension(url, mime) {
  const path = (url || '').split('?')[0].split('#')[0];
  const m = path.match(/\.(mp4|webm|mkv|mov|avi|flv|m4v|mp3|m4a|wav|ogg|m3u8|mpd)$/i);
  if (m) return m[1].toLowerCase();
  if (mime && mime.indexOf('audio') >= 0) return 'mp3';
  if (mime && mime.indexOf('video') >= 0) return 'mp4';
  return 'mp4';
}

async function enqueue({ url, filename, referer, mime, fromCapture, source }) {
  if (!/^https?:\/\//i.test(url || '')) return { ok: false, error: 'unsupported URL' };
  const payload = {
    action: 'enqueue',
    url,
    filename: cleanFileName(filename),
    referer: referer || '',
    source_url: source || referer || '',
    cookies: await cookieHeader(url),
    media: !fromCapture // informational only
  };
  const result = await sendToApp(payload);
  if (result && result.ok) {
    await notify('MyDM', `Queued: ${payload.filename || new URL(url).hostname}`);
  } else {
    await notify('MyDM', 'Could not reach the desktop app. Is it running?');
  }
  return result;
}

async function notify(title, message) {
  try {
    await chrome.notifications.create({
      type: 'basic',
      iconUrl: chrome.runtime.getURL('icons/icon48.png'),
      title,
      message
    });
  } catch (e) { /* notifications are optional */ }
}

/* ------------------------------------------------------------------ */
/* browser download capture                                            */
/* ------------------------------------------------------------------ */

chrome.downloads.onCreated.addListener(async (item) => {
  const { captureDownloads } = await chrome.storage.local.get({ captureDownloads: true });
  if (!captureDownloads || !item || !item.url) return;
  if (!/^https?:\/\//i.test(item.url)) return;   // skip blob:/data:/file:
  const name = item.filename ? item.filename.split(/[\\/]/).pop() : '';
  const result = await enqueue({
    url: item.url,
    filename: name,
    referer: item.referrer,
    fromCapture: true,
    source: item.referrer
  });
  if (result && result.ok) {
    try {
      await chrome.downloads.cancel(item.id);
      await chrome.downloads.erase({ id: item.id });
    } catch (e) { /* already finished */ }
  }
});

/* ------------------------------------------------------------------ */
/* network sniffing: media responses that never reach the DOM          */
/* ------------------------------------------------------------------ */
try {
  chrome.webRequest.onHeadersReceived.addListener((details) => {
    if (!details.tabId || details.tabId < 0) return;
    const header = (details.responseHeaders || []).find(
      (h) => h.name && h.name.toLowerCase() === 'content-type');
    const type = header ? (header.value || '') : '';
    if (!/^(video|audio)\//i.test(type) && !/mpegurl|dash\+xml/i.test(type)) return;
    chrome.tabs.sendMessage(details.tabId, {
      type: 'mediaDetected', url: details.url, contentType: type,
    }).catch(() => {});
  }, { urls: ['<all_urls>'] }, ['responseHeaders']);
} catch (e) { /* webRequest unavailable */ }

/* ------------------------------------------------------------------ */
/* messages from content scripts + popup                               */
/* ------------------------------------------------------------------ */

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  (async () => {
    if (!message || typeof message !== 'object') return sendResponse({ ok: false });
    switch (message.type) {
      case 'download': {
        const referer = sender.tab && sender.tab.url ? sender.tab.url : message.pageUrl;
        let filename = message.filename;
        if (!filename && message.title) {
          filename = cleanFileName(message.title) + '.' + guessExtension(message.url, message.mime);
        }
        const result = await enqueue({
          url: message.url,
          filename,
          referer,
          fromCapture: false,
          source: referer
        });
        return sendResponse(result);
      }
      case 'showFileInfo': {
        const referer = sender.tab && sender.tab.url ? sender.tab.url : message.pageUrl;
        const filename = cleanFileName(message.title || '') + '.' +
          guessExtension(message.url, message.mime);
        const result = await postToApp('/file-info', {
          action: 'fileInfo',
          url: message.url,
          title: message.title || '',
          filename,
          mime: message.mime || '',
          referer: referer || '',
          source_url: referer || '',
          cookies: await cookieHeader(message.url),
          page_url: message.pageUrl || ''
        });
        return sendResponse(result);
      }
      case 'streamSizes': {
        const referer = sender.tab && sender.tab.url ? sender.tab.url : '';
        return sendResponse(await postToApp('/stream-sizes', {
          action: 'streamSizes', url: message.pageUrl || referer, referer,
        }));
      }
      case 'probeSizes': {
        const referer = sender.tab && sender.tab.url ? sender.tab.url : '';
        const result = await postToApp('/probe', {
          action: 'probe', urls: message.urls || [], referer,
        });
        return sendResponse(result);
      }
      case 'downloadAll': {
        const items = message.items || [];
        const results = [];
        for (const item of items) {
          results.push(await enqueue({
            url: item.url,
            filename: cleanFileName(item.title || '') + '.' + guessExtension(item.url, item.mime),
            referer: item.pageUrl, fromCapture: false, source: item.pageUrl,
          }));
        }
        return sendResponse({ ok: results.some((r) => r && r.ok), count: results.length });
      }
      case 'ping':
        return sendResponse(await pingApp());
      case 'status':
        return sendResponse(await pingApp());
      default:
        return sendResponse({ ok: false, error: 'unknown message' });
    }
  })();
  return true; // keep the message channel open for the async response
});

/* ------------------------------------------------------------------ */
/* context menu                                                        */
/* ------------------------------------------------------------------ */

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: 'mydm-download',
    title: 'Download with MyDM',
    contexts: ['link', 'video', 'audio', 'selection', 'page', 'image']
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== 'mydm-download') return;
  const url = info.linkUrl || info.srcUrl ||
    (info.selectionText && /^https?:\/\//i.test(info.selectionText.trim())
      ? info.selectionText.trim()
      : null) || (tab && tab.url);
  if (!url) return;
  await enqueue({
    url,
    filename: info.linkUrl ? '' : undefined,
    referer: tab && tab.url,
    fromCapture: false
  });
});
```

### `extension/content.js`

```javascript
/* MyDM content script.
 *
 * Mirrors the IDM flow: watch <video>/<audio> elements and media requests,
 * place a small "Download this video" button over the video, and when clicked
 * ask the desktop app to show its "Download File Info" dialog.
 */
(() => {
  'use strict';
  if (window.__mydm_content__) return;
  window.__mydm_content__ = true;

  // Some players use ".mp4/?token=" (a slash before the query string).
  const MEDIA_EXT = /\.(mp4|webm|mkv|mov|avi|flv|m4v|mp3|m4a|wav|ogg|m3u8|mpd|ts)\/?(\?|#|$)/i;
  const JS_VIDEO_URL = /(?:video_alt_url2|video_alt_url|video_url|video_hd_url|download_url)\s*:\s*(['"])(https?:\/\/.*?)\1/gi;
  const STREAM_HINT = /(m3u8|mpd|manifest|playlist|master\.|\.ts(\?|#|$))(?:\/|$|[?#])/i;
  const candidates = new Map();          // url -> {url, title, mime, element}
  const buttons = new Map();             // element -> button DOM node
  const sizes = new Map();               // url -> byte count
  const streamMeta = new Map();          // url -> {label, size, kind}
  let probeTimer = 0, metaRequested = false;
  let scanTimer = 0, renderTimer = 0, hidden = new WeakSet();
  let dragState = null;
  let streamActive = false;   // button only appears once media is playing/streamed
  let tipArmed = true, tipTimer = 0, tipHideTimer = 0;

  const hasRuntime = () => !!(window.chrome && chrome.runtime && chrome.runtime.sendMessage) ||
                           !!(window.browser && browser.runtime && browser.runtime.sendMessage);

  function sendMessage(message, callback) {
    if (window.browser && browser.runtime && browser.runtime.sendMessage) {
      browser.runtime.sendMessage(message).then((r) => callback && callback(r), () => callback && callback(null));
    } else if (window.chrome && chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime.sendMessage(message, (r) => callback && callback(r));
    } else if (callback) {
      callback(null);
    }
  }

  function guessMime(url) {
    if (/\.m3u8(\?|$)/i.test(url)) return 'application/vnd.apple.mpegurl';
    if (/\.mpd(\?|$)/i.test(url)) return 'application/dash+xml';
    if (/\.(webm|mkv|mov|avi|flv)(\?|$)/i.test(url)) return 'video/webm';
    if (/\.(mp3|m4a|wav|ogg)(\?|$)/i.test(url)) return 'audio/mpeg';
    return 'video/mp4';
  }

  function docTitle() {
    const og = document.querySelector('meta[property="og:title"]');
    let t = (og && og.content) || document.title || 'video';
    t = String(t).replace(/^\(\d+\)\s*/, '').replace(/[\r\n\t]+/g, ' ').trim();
    return t.slice(0, 120) || 'video';
  }

  function titleFor(el) {
    try {
      const holder = el.closest('article, [role="main"], .player, #player');
      const h = holder && holder.querySelector('h1, h2, [class*="title"]');
      if (h && h.textContent && h.textContent.trim()) return h.textContent.trim().slice(0, 120);
    } catch (e) { /* ignore */ }
    return docTitle();
  }

  function looksLikeMedia(url) {
    return MEDIA_EXT.test(url) || STREAM_HINT.test(url);
  }

  function addCandidate(rawUrl, title, mime, element) {
    try {
      if (!rawUrl || /^(blob:|data:|about:|javascript:)/i.test(rawUrl)) return;
      const u = new URL(rawUrl, location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
      if (!looksLikeMedia(u.href) && !(mime && /^(video|audio)\//.test(mime))) return;
      const key = u.href;
      const existing = candidates.get(key);
      if (existing) {
        if (element && !existing.element) existing.element = element;
        return;
      }
      candidates.set(key, { url: key, title: title || docTitle(),
                            mime: mime || guessMime(key), element: element || null });
      scheduleRender();
    } catch (e) { /* invalid URL */ }
  }

  /* ---------------------------------------------------------------- */
  /* IDM-style floating button                                         */
  /* ---------------------------------------------------------------- */
  const CSS = `
    #mydm-style{display:none}
    .mydm-vbtn{position:fixed;z-index:2147483647;display:flex;align-items:center;gap:3px;
      height:20px;padding:0 2px 0 5px;font:11px Arial,Helvetica,sans-serif;color:#123;
      background:linear-gradient(#fff,#d8e2f0);border:1px solid #93a4bd;border-radius:2px;
      box-shadow:0 1px 3px rgba(0,0,0,.35);cursor:default;white-space:nowrap}
    .mydm-vbtn .mydm-play{color:#1fbb4f;font-size:11px;line-height:1}
    .mydm-vbtn .mydm-label{color:#045;cursor:pointer}
    .mydm-vbtn .mydm-mini{border:1px solid #9aabc0;background:#eef3fa;color:#456;
      font:10px Arial;padding:0 3px;line-height:14px;height:15px;cursor:pointer;border-radius:2px}
    .mydm-vbtn .mydm-mini:hover{background:#fff}
    .mydm-vbtn .mydm-caret{font-size:9px;padding:0 2px}
    .mydm-tip{position:fixed;z-index:2147483647;background:#fff;border:1px solid #99a;
      color:#111;font:11px Arial;padding:5px 8px;border-radius:3px;box-shadow:0 2px 6px rgba(0,0,0,.3);
      pointer-events:none;display:none;max-width:280px;white-space:pre-line}
    .mydm-dd{position:fixed;z-index:2147483647;min-width:300px;max-width:420px;
      max-width:calc(100vw - 16px);max-height:calc(100vh - 16px);overflow-y:auto;
      background:#f5f6f8;border:1px solid #8899aa;border-radius:3px;box-shadow:0 3px 12px rgba(0,0,0,.45);
      font:11px Arial,Helvetica,sans-serif;color:#123;display:none;padding:3px}
    .mydm-dd .mydm-all{padding:4px 7px;cursor:pointer;border-bottom:1px solid #ccd4de}
    .mydm-dd .mydm-all:hover{background:#dce8f6}
    .mydm-dd .mydm-item{padding:4px 7px;cursor:pointer;display:flex;gap:6px}
    .mydm-dd .mydm-item:hover{background:#dce8f6}
    .mydm-dd .mydm-item span:first-child{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .mydm-dd .mydm-item span:last-child{color:#456}
    #mydm-toast{position:fixed;right:16px;bottom:16px;z-index:2147483647;padding:11px 15px;
      background:#3ddc84;color:#0b2a19;font:600 13px system-ui,sans-serif;border-radius:9px;
      box-shadow:0 8px 24px rgba(0,0,0,.5);opacity:0;transition:opacity .2s;pointer-events:none}
  `;

  function ensureStyle() {
    if (document.getElementById('mydm-style')) return;
    const style = document.createElement('style');
    style.id = 'mydm-style';
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  function bestCandidate(element) {
    let list = Array.from(candidates.values());
    if (element) {
      const owned = list.filter((c) => c.element === element);
      if (owned.length) list = owned;
    }
    return list.find((c) => /\.m3u8$|\.mpd$/i.test(c.url.split('?')[0]) === false) || list[0];
  }

  function ensureButton(element) {
    ensureStyle();
    let btn = buttons.get(element);
    if (btn && document.contains(btn)) return btn;
    btn = document.createElement('div');
    btn.className = 'mydm-vbtn';
    btn.innerHTML =
      '<span class="mydm-play">▶</span>' +
      '<span class="mydm-label">Download this video</span>' +
      '<button class="mydm-mini mydm-caret" title="Captured streams">▾</button>' +
      '<button class="mydm-mini mydm-info" title="Download options">i</button>' +
      '<button class="mydm-mini mydm-close" title="Hide">×</button>';
    (document.body || document.documentElement).appendChild(btn);
    btn.querySelector('.mydm-label').addEventListener('click', () => {
      if (btn._moved) { btn._moved = false; return; }
      showInfo(element);
    });
    btn.querySelector('.mydm-play').addEventListener('click', () => {
      if (btn._moved) { btn._moved = false; return; }
      showInfo(element);
    });
    btn.querySelector('.mydm-info').addEventListener('click', () => showInfo(element));
    btn.querySelector('.mydm-caret').addEventListener('click', (e) => {
      e.stopPropagation();
      toggleDropdown(element, btn);
    });
    btn.addEventListener('mousedown', (e) => {
      if (e.target.closest('.mydm-mini')) return;
      const rect = btn.getBoundingClientRect();
      dragState = { btn, sx: e.clientX, sy: e.clientY,
                    left: rect.left, top: rect.top, moved: false };
      e.preventDefault();
    });
    btn.querySelector('.mydm-close').addEventListener('click', (e) => {
      e.stopPropagation();
      hidden.add(element);
      btn.style.display = 'none';
      hideDropdown();
    });
    btn.addEventListener('mouseenter', () => {
      if (!tipArmed) return;
      clearTimeout(tipTimer);
      tipTimer = setTimeout(() => displayTooltip(btn, element), 400);
    });
    btn.addEventListener('mouseleave', () => {
      clearTimeout(tipTimer);
      hideTooltip();
      tipArmed = true;   // only re-arm after leaving and hovering again
    });
    btn._dropdown = null;
    buttons.set(element, btn);
    return btn;
  }

  function positionButton(element, btn) {
    if (btn && btn._pinned) return;   // user dragged it — keep their position
    if (!element || !element.isConnected) return;
    const rect = element.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 30) { btn.style.display = 'none'; return; }
    if (hidden.has(element)) { btn.style.display = 'none'; return; }
    btn.style.display = 'flex';
    btn.style.top = Math.max(0, Math.round(rect.top - 22)) + 'px';
    btn.style.left = Math.max(0, Math.round(rect.right - 172)) + 'px';
  }

  function scheduleRender() {
    if (renderTimer) return;
    renderTimer = setTimeout(() => {
      renderTimer = 0;
      render();
    }, 120);
    clearTimeout(probeTimer);
    probeTimer = setTimeout(probeSizes, 900);
  }

  function render() {
    if (!streamActive || !candidates.size) return;
    const media = Array.from(document.querySelectorAll('video,audio'));
    const targets = media.length ? media : [findPlayerElement()];
    targets.forEach((el) => {
      const candidate = bestCandidate(el);
      if (!candidate || hidden.has(el)) return;
      const btn = ensureButton(el);
      btn._candidate = candidate;
      positionButton(el, btn);
    });
    // Remove buttons whose element disappeared.
    buttons.forEach((btn, el) => {
      if (!el.isConnected || !candidates.size) { btn.remove(); buttons.delete(el); }
    });
  }

  function repositionAll() {
    buttons.forEach((btn, el) => positionButton(el, btn));
  }

  function toast(message) {
    try {
      let el = document.getElementById('mydm-toast');
      if (!el) {
        el = document.createElement('div');
        el.id = 'mydm-toast';
        (document.body || document.documentElement).appendChild(el);
      }
      el.textContent = message;
      el.style.opacity = '1';
      clearTimeout(el.__timer);
      el.__timer = setTimeout(() => { el.style.opacity = '0'; }, 2800);
    } catch (e) { /* ignore */ }
  }

  function formatBytes(bytes) {
    if (!bytes || bytes < 0) return '?';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0, value = bytes;
    while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
    return `${i === 0 ? value.toFixed(0) : value.toFixed(2)} ${units[i]}`;
  }

  function shorten(text, max = 52) {
    const value = String(text || 'Untitled');
    return value.length > max ? value.slice(0, max - 3) + '...' : value;
  }

  function fileKind(url, mime) {
    if (/\.m3u8(\?|$)/i.test(url) || /mpegurl/i.test(mime || '')) return 'M3U8';
    if (/\.mpd(\?|$)/i.test(url) || /dash/i.test(mime || '')) return 'MPD';
    const ext = (url.split('?')[0].match(/\.(mp4|webm|mkv|mov|mp3|m4a|flac|ogg)(\/|$)/i) || [])[1];
    return (ext || (mime || '').replace(/^video\//i, '') || 'media').toUpperCase();
  }

  function requestStreamMeta() {
    if (metaRequested || !hasRuntime()) return;
    metaRequested = true;
    sendMessage({ type: 'streamSizes', pageUrl: location.href }, (response) => {
      if (!response || !response.ok || !Array.isArray(response.items)) return;
      response.items.forEach((item) => {
        if (!item.url) return;
        streamMeta.set(item.url, item);
        if (item.size > 0) sizes.set(item.url, item.size);
      });
      scheduleRender();
    });
  }

  function probeSizes() {
    requestStreamMeta();
    const urls = Array.from(candidates.keys()).filter((u) => !sizes.has(u));
    if (!urls.length || !hasRuntime()) return;
    sendMessage({ type: 'probeSizes', urls }, (response) => {
      if (!response || !response.ok || !response.sizes) return;
      Object.entries(response.sizes).forEach(([url, size]) => {
        if (size > 0) sizes.set(url, size);
      });
      const tooltip = document.querySelector('.mydm-tip');
      if (tooltip && tooltip._element && tooltip.style.display === 'block') {
        displayTooltip(null, tooltip._element);
      }
      const dd = document.querySelector('.mydm-dd');
      if (dd && dd._element) renderDropdown(dd._element, buttons.get(dd._element));
    });
  }

  function tooltipText(element) {
    const list = Array.from(candidates.values());
    const owned = element ? list.filter((c) => c.element === element) : [];
    const items = owned.length ? owned : list;
    const first = items[0];
    if (!first) return 'Download this video with MyDM';
    const header = 'Download this video with MyDM';
    if (items.length === 1) {
      const metaInfo = streamMeta.get(first.url);
      const kind = metaInfo ? `${metaInfo.label} (${metaInfo.kind})` : fileKind(first.url, first.mime);
      const size = sizes.get(first.url);
      return `${header}\n${shorten(first.title, 44)}\n${kind}${size ? ', ' + formatBytes(size) : ''}`;
    }
    const kinds = {};
    items.forEach((c) => {
      const k = fileKind(c.url, c.mime);
      kinds[k] = (kinds[k] || 0) + 1;
    });
    const summary = Object.entries(kinds).map(([k, n]) => `${n} ${k} file${n > 1 ? 's' : ''}`).join(', ');
    return `${header}\n(${summary})`;
  }

  function displayTooltip(btn, element) {
    tipArmed = false;
    clearTimeout(tipHideTimer);
    let tip = document.querySelector('.mydm-tip');
    if (!tip) {
      tip = document.createElement('div');
      tip.className = 'mydm-tip';
      (document.body || document.documentElement).appendChild(tip);
    }
    tip.textContent = tooltipText(element);
    tip._element = element;
    const rect = (btn || buttons.get(element)).getBoundingClientRect();
    tip.style.display = 'block';
    tip.style.left = Math.max(0, Math.round(rect.left)) + 'px';
    const top = Math.round(rect.top - tip.offsetHeight - 5);
    tip.style.top = Math.max(0, top) + 'px';
    tipHideTimer = setTimeout(hideTooltip, 4000);
  }

  function hideTooltip() {
    clearTimeout(tipHideTimer);
    const tip = document.querySelector('.mydm-tip');
    if (tip) tip.style.display = 'none';
  }

  function hideDropdown() {
    const dd = document.querySelector('.mydm-dd');
    if (dd) dd.style.display = 'none';
  }

  function toggleDropdown(element, btn) {
    let dd = document.querySelector('.mydm-dd');
    if (dd && dd.style.display === 'block' && dd._element === element) {
      hideDropdown();
      return;
    }
    renderDropdown(element, btn);
    dd = document.querySelector('.mydm-dd');
    if (!dd) return;
    dd._element = element;
    const rect = btn.getBoundingClientRect();
    dd.style.display = 'block';
    const maxLeft = Math.max(4, window.innerWidth - dd.offsetWidth - 8);
    const maxTop = Math.max(4, window.innerHeight - dd.offsetHeight - 8);
    dd.style.left = Math.min(Math.max(0, Math.round(rect.left)), maxLeft) + 'px';
    dd.style.top = Math.min(Math.round(rect.bottom + 3), maxTop) + 'px';
  }

  function renderDropdown(element, btn) {
    let dd = document.querySelector('.mydm-dd');
    if (!dd) {
      dd = document.createElement('div');
      dd.className = 'mydm-dd';
      (document.body || document.documentElement).appendChild(dd);
    }
    dd._element = element;
    dd.textContent = '';
    const list = Array.from(candidates.values());
    const all = document.createElement('div');
    all.className = 'mydm-all';
    all.textContent = 'Download all';
    all.addEventListener('click', () => {
      hideDropdown();
      sendMessage({ type: 'downloadAll', items: list.map((c) => ({
        url: c.url, title: c.title, mime: c.mime, pageUrl: location.href,
      })) }, () => toast(`Queued ${list.length} file(s)`));
    });
    dd.appendChild(all);
    list.slice(0, 20).forEach((candidate) => {
      const row = document.createElement('div');
      row.className = 'mydm-item';
      const name = document.createElement('span');
      const full = candidate.title || 'Untitled';
      name.textContent = shorten(full, 52);
      name.title = full;
      const meta = document.createElement('span');
      const metaInfo = streamMeta.get(candidate.url);
      const label = metaInfo ? `${metaInfo.label} · ${metaInfo.kind}` : fileKind(candidate.url, candidate.mime);
      meta.textContent = `${label}${
        sizes.get(candidate.url) ? ', ' + formatBytes(sizes.get(candidate.url)) : ''}`;
      row.appendChild(name);
      row.appendChild(meta);
      row.addEventListener('click', () => {
        hideDropdown();
        sendMessage({ type: 'showFileInfo', url: candidate.url, title: candidate.title,
                      mime: candidate.mime, pageUrl: location.href }, (resp) => {
          toast(resp && resp.ok ? 'Opened Download File Info' : 'App offline');
        });
      });
      dd.appendChild(row);
    });
  }

  function showInfo(element) {
    const btn = buttons.get(element);
    const candidate = (btn && btn._candidate) || bestCandidate(element);
    if (!candidate) return;
    if (!hasRuntime()) { toast('Extension bridge unavailable'); return; }
    sendMessage({
      type: 'showFileInfo',
      url: candidate.url,
      title: candidate.title,
      mime: candidate.mime,
      pageUrl: location.href
    }, (resp) => {
      toast(resp && resp.ok ? 'Opened Download File Info' :
        'App offline — start MyDM');
    });
  }

  /* ---------------------------------------------------------------- */
  /* JS player detection (Kaltura / JW / video.js)                     */
  /* ---------------------------------------------------------------- */
  function findPlayerElement() {
    const selectors = ['#kt_player', '.kt-player', '#player', '.player',
                       '.video-holder', '.player-wrap', '.fp-player',
                       'video', 'audio'];
    for (const selector of selectors) {
      try {
        const el = document.querySelector(selector);
        if (el && el.getBoundingClientRect().width > 100) return el;
      } catch (e) { /* ignore */ }
    }
    return document.body || document.documentElement;
  }

  function scanScripts() {
    let text = '';
    try {
      text = Array.from(document.scripts).map((s) => s.textContent || '').join('\n');
    } catch (e) { /* ignore */ }
    const player = findPlayerElement();
    // Player configs put media URLs in quoted strings (video_url, sources,
    // file, src, ...).  Rather than hard-code every player's schema, inspect
    // every quoted HTTP URL in inline scripts and keep the media-looking ones.
    const quoted = /(['"])(https?:\/\/[^'"\s]+)\1/g;
    let match, count = 0;
    JS_VIDEO_URL.lastIndex = 0;
    while ((match = JS_VIDEO_URL.exec(text)) && count < 150) {
      const url = match[2].replace(/\\\//g, '/').replace(/\\u0026/g, '&').replace(/&amp;/g, '&');
      addCandidate(url, docTitle(), guessMime(url), player);
      count++;
    }
    while ((match = quoted.exec(text)) && count < 150) {
      const url = match[2].replace(/\\\//g, '/').replace(/\\u0026/g, '&').replace(/&amp;/g, '&');
      if (!looksLikeMedia(url)) continue;
      addCandidate(url, docTitle(), guessMime(url), player);
      count++;
    }
  }

  /* ---------------------------------------------------------------- */
  /* media element detection                                           */
  /* ---------------------------------------------------------------- */
  function scan(root) {
    // IDM only lists the stream actually playing: media URLs come from the
    // <video> element and network sniffing, not from all quality variants
    // declared in the page scripts.  A quality switch adds the new URL here.
    const scope = root || document;
    let media = [];
    try {
      media = Array.prototype.slice.call(scope.querySelectorAll('video,audio,source'));
    } catch (e) { /* ignore */ }
    if (scope.tagName && /^(VIDEO|AUDIO|SOURCE)$/i.test(scope.tagName)) media.push(scope);
    media.forEach((el) => {
      try {
        const url = el.currentSrc || el.src || '';
        if (url && !/^blob:/i.test(url)) {
          const owner = el.tagName === 'SOURCE' ? (el.parentElement || el) : el;
          addCandidate(url, titleFor(owner), owner.tagName, owner);
        }
        if (el.tagName !== 'SOURCE' && (el.readyState >= 2 || !el.paused)) {
          streamActive = true;
        }
        if (!el.__mydmBound && el.tagName !== 'SOURCE') {
          el.__mydmBound = true;
          ['loadedmetadata', 'canplay', 'play', 'playing', 'emptied'].forEach((evt) => {
            el.addEventListener(evt, () => {
              if (evt === 'play' || evt === 'playing') streamActive = true;
              const u = el.currentSrc || el.src;
              if (u && !/^blob:/i.test(u)) addCandidate(u, titleFor(el), el.tagName, el);
              scheduleRender();
            }, true);
          });
        }
      } catch (e) { /* ignore */ }
    });
  }

  function requestScan() {
    if (scanTimer) return;
    scanTimer = setTimeout(() => { scanTimer = 0; scan(document); }, 200);
  }

  try {
    const observer = new MutationObserver((mutations) => {
      let hit = false;
      for (const m of mutations) {
        if (m.type === 'attributes' && m.target && /^(VIDEO|AUDIO|SOURCE)$/i.test(m.target.tagName)) hit = true;
        (m.addedNodes || []).forEach((node) => {
          if (node.nodeType === 1) {
            if (/^(VIDEO|AUDIO|SOURCE)$/i.test(node.tagName) ||
                (node.querySelector && node.querySelector('video,audio,source'))) hit = true;
          }
        });
      }
      if (hit) requestScan();
    });
    observer.observe(document.documentElement || document, {
      childList: true, subtree: true,
      attributes: true, attributeFilter: ['src', 'data-src', 'currentSrc']
    });
  } catch (e) { /* ignore */ }

  /* Watch network requests for manifests/direct media (HLS, DASH, MP4). */
  try {
    const origFetch = window.fetch;
    if (typeof origFetch === 'function') {
      window.fetch = function (input) {
        try {
          const u = typeof input === 'string' ? input : (input && input.url);
          if (u && looksLikeMedia(u)) addCandidate(u, docTitle());
        } catch (e) { /* ignore */ }
        return origFetch.apply(this, arguments);
      };
    }
    const origOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      try { if (url && looksLikeMedia(url)) addCandidate(url, docTitle()); } catch (e) { /* ignore */ }
      return origOpen.apply(this, arguments);
    };
  } catch (e) { /* ignore */ }

  // Background webRequest sniffing can hand us media URLs that never appear
  // in the DOM (MSE/blob players, XHR-delivered manifests).
  try {
    const runtime = (window.browser && browser.runtime) ||
                    (window.chrome && chrome.runtime) || null;
    if (runtime && runtime.onMessage) {
      runtime.onMessage.addListener((message) => {
        if (message && message.type === 'mediaDetected' && message.url) {
          streamActive = true;   // a real network media stream was observed
          addCandidate(message.url, message.title || docTitle(),
                       message.contentType || guessMime(message.url), findPlayerElement());
          scheduleRender();
        }
      });
    }
  } catch (e) { /* ignore */ }

  document.addEventListener('mousemove', (event) => {
    if (!dragState) return;
    const dx = event.clientX - dragState.sx;
    const dy = event.clientY - dragState.sy;
    if (Math.abs(dx) + Math.abs(dy) > 3) dragState.moved = true;
    dragState.btn.style.left = Math.max(0, Math.round(dragState.left + dx)) + 'px';
    dragState.btn.style.top = Math.max(0, Math.round(dragState.top + dy)) + 'px';
    dragState.btn._pinned = true;
  });
  document.addEventListener('mouseup', () => {
    if (!dragState) return;
    dragState.btn._moved = dragState.moved;
    dragState = null;
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('.mydm-dd') && !event.target.closest('.mydm-vbtn')) {
      hideDropdown();
    }
  });

  window.addEventListener('scroll', repositionAll, true);
  window.addEventListener('resize', repositionAll);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => { scan(document); }, { once: true });
  } else {
    scan(document);
  }
  setInterval(() => { scan(document); repositionAll(); }, 2000);
})();
```

### `extension/generate_icons.py`

```python
"""Generate the extension PNG icons using only the standard library."""

import os
import struct
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(HERE, "icons")


def chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def make_icon(size: int) -> bytes:
    rows = []
    for y in range(size):
        row = bytearray([0])  # PNG filter: none
        for x in range(size):
            nx, ny = (x + 0.5) / size, (y + 0.5) / size
            # Rounded-square blue badge.
            edge = 0.06
            inside = (edge < nx < 1 - edge) and (edge < ny < 1 - edge)
            # Round the four corners.
            cx = min(nx, 1 - nx) - edge
            cy = min(ny, 1 - ny) - edge
            if cx < 0 and cy < 0 and (cx * cx + cy * cy) > edge * edge:
                inside = False
            if not inside:
                row.extend((0, 0, 0, 0))
                continue

            # White download arrow: vertical shaft + downward triangle.
            shaft = 0.40 < nx < 0.60 and 0.24 < ny < 0.60
            tri = (0.60 <= ny < 0.78 and
                   abs(nx - 0.5) < (0.78 - ny) * 1.15)
            if shaft or tri:
                row.extend((255, 255, 255, 255))
            else:
                row.extend((37, 99, 235, 255))  # #2563eb
        rows.append(bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # RGBA, 8-bit
    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(raw, 9)) +
            chunk(b"IEND", b""))


def main() -> None:
    os.makedirs(ICON_DIR, exist_ok=True)
    for size in (16, 32, 48, 128):
        path = os.path.join(ICON_DIR, f"icon{size}.png")
        with open(path, "wb") as fh:
            fh.write(make_icon(size))
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
```

### `extension/manifest.json`

```json
{
  "manifest_version": 3,
  "name": "MyDM Integration",
  "short_name": "MyDM",
  "version": "1.0.0",
  "description": "Captures browser downloads and detects streaming video, sending them to the MyDM desktop app.",
  "permissions": [
    "downloads",
    "webRequest",
    "declarativeNetRequest",
    "nativeMessaging",
    "scripting",
    "tabs",
    "cookies",
    "contextMenus",
    "storage",
    "activeTab",
    "notifications"
  ],
  "host_permissions": [
    "<all_urls>",
    "http://127.0.0.1/*",
    "http://localhost/*"
  ],
  "background": { "service_worker": "background.js" },
  "content_scripts": [
    {
      "matches": ["http://*/*", "https://*/*", "file:///*"],
      "js": ["content.js"],
      "run_at": "document_start",
      "all_frames": true
    }
  ],
  "action": {
    "default_popup": "popup.html",
    "default_icon": {
      "16": "icons/icon16.png",
      "48": "icons/icon48.png",
      "128": "icons/icon128.png"
    }
  },
  "icons": {
    "16": "icons/icon16.png",
    "32": "icons/icon32.png",
    "48": "icons/icon48.png",
    "128": "icons/icon128.png"
  }
}
```

### `extension/popup.html`

```html
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <style>
    body { width: 270px; font: 13px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif;
           margin: 0; color: #e7ebf0; background: #171d26; }
    header { display: flex; align-items: center; gap: 9px; padding: 12px 14px;
             background: #222b38; border-bottom: 1px solid #354153; }
    header img { width: 28px; height: 28px; }
    header b { font-size: 14px; }
    main { padding: 12px 14px; }
    .row { display: flex; align-items: center; gap: 8px; margin: 9px 0; }
    .status { padding: 8px 10px; border-radius: 8px; font-size: 12px;
              background: #2a3341; margin-bottom: 10px; }
    .status.on { background: #173a29; color: #6ff0a6; }
    .status.off { background: #3a2020; color: #ff9b9b; }
    button { border: 0; border-radius: 7px; background: #3ddc84; color: #0b2a19;
             font-weight: 700; padding: 8px 10px; cursor: pointer; width: 100%; }
    button:hover { background: #5ee89e; }
    a { color: #7fb4ff; font-size: 12px; }
    small { color: #8d9aab; display: block; margin-top: 10px; line-height: 1.5; }
  </style>
</head>
<body>
  <header>
    <img src="icons/icon48.png" alt="">
    <b>MyDM</b>
  </header>
  <main>
    <div id="status" class="status">Checking app…</div>
    <label class="row"><input type="checkbox" id="capture"> Capture browser downloads</label>
    <label class="row"><input type="checkbox" id="detect"> Detect streaming video</label>
    <button id="addpage">Download current page as file</button>
    <small id="appurl"></small>
    <a href="#" id="openapp">Open app status page</a>
  </main>
  <script src="popup.js"></script>
</body>
</html>
```

### `extension/popup.js`

```javascript
/* Popup UI: status, capture toggles, quick "add current page". */

document.addEventListener('DOMContentLoaded', async () => {
  const statusEl = document.getElementById('status');
  const capture = document.getElementById('capture');
  const detect = document.getElementById('detect');
  const appUrlEl = document.getElementById('appurl');

  const state = await chrome.storage.local.get({
    captureDownloads: true,
    detectMedia: true,
    appUrl: 'http://127.0.0.1:20260'
  });
  capture.checked = state.captureDownloads;
  detect.checked = state.detectMedia;
  appUrlEl.textContent = 'Engine: ' + state.appUrl;

  const status = await chrome.runtime.sendMessage({ type: 'status' });
  statusEl.textContent = status && status.ok ? '● Desktop app is running'
                                             : '● Desktop app is OFFLINE';
  statusEl.className = 'status ' + (status && status.ok ? 'on' : 'off');

  capture.addEventListener('change', () =>
    chrome.storage.local.set({ captureDownloads: capture.checked }));
  detect.addEventListener('change', () =>
    chrome.storage.local.set({ detectMedia: detect.checked }));

  document.getElementById('openapp').addEventListener('click', (event) => {
    event.preventDefault();
    chrome.tabs.create({ url: state.appUrl + '/' });
  });

  document.getElementById('addpage').addEventListener('click', async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !/^https?:/.test(tab.url || '')) return;
    const result = await chrome.runtime.sendMessage({
      type: 'download',
      url: tab.url,
      title: tab.title || 'page',
      pageUrl: tab.url
    });
    statusEl.textContent = result && result.ok ? '● Queued in desktop app' : '● Could not queue';
    statusEl.className = 'status ' + (result && result.ok ? 'on' : 'off');
  });
});
```

### `firefox_extension/background.js`

```javascript
/* Firefox WebExtension background script. Uses the promise-based browser.* API. */

const HOST_NAME = 'com.mydm.host';
const DEFAULT_APP_URL = 'http://127.0.0.1:20260';

browser.storage.local.get({
  appUrl: DEFAULT_APP_URL, captureDownloads: true, detectMedia: true
}).then((defaults) => {
  if (!defaults._initialized) {
    browser.storage.local.set({ ...defaults, _initialized: true });
  }
});

/* ------------------------------------------------------------------ */
/* transport: native messaging with HTTP IPC fallback                  */
/* ------------------------------------------------------------------ */
let nativePort = null;
let nativeEnabled = true;
let nextId = 1;
const pending = new Map();

function connectNative() {
  if (!nativeEnabled) return null;
  if (nativePort) return nativePort;
  try {
    nativePort = browser.runtime.connectNative(HOST_NAME);
    nativePort.onMessage.addListener((msg) => {
      const resolve = pending.get(msg && msg.id);
      if (resolve) { pending.delete(msg.id); resolve(msg); }
    });
    nativePort.onDisconnect.addListener(() => {
      pending.forEach((resolve) => resolve({ ok: false }));
      pending.clear();
      nativePort = null;
    });
    return nativePort;
  } catch (e) {
    nativeEnabled = false;
    return null;
  }
}

async function httpPost(path, body) {
  const { appUrl } = await browser.storage.local.get({ appUrl: DEFAULT_APP_URL });
  try {
    const response = await fetch((appUrl || DEFAULT_APP_URL) + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    return response.ok ? await response.json() : { ok: false };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}

async function postToApp(path, payload) {
  const port = connectNative();
  if (port) {
    const result = await new Promise((resolve) => {
      const id = nextId++;
      const timer = setTimeout(() => { pending.delete(id); resolve({ ok: false }); }, 6000);
      pending.set(id, (msg) => { clearTimeout(timer); resolve(msg); });
      try { port.postMessage({ id, ...payload }); }
      catch (e) { clearTimeout(timer); pending.delete(id); resolve({ ok: false }); }
    });
    if (result && result.ok) return result;
  }
  return httpPost(path, payload);
}

async function sendToApp(payload) {
  return postToApp('/enqueue', payload);
}

async function pingApp() {
  const { appUrl } = await browser.storage.local.get({ appUrl: DEFAULT_APP_URL });
  try {
    const response = await fetch((appUrl || DEFAULT_APP_URL) + '/ping', { cache: 'no-store' });
    return { ok: response.ok, appUrl: appUrl || DEFAULT_APP_URL };
  } catch (e) {
    return { ok: false, appUrl: appUrl || DEFAULT_APP_URL };
  }
}

async function cookiesFor(url) {
  try {
    const cookies = await browser.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join('; ');
  } catch (e) { return ''; }
}

function clean(name) {
  return String(name || '').replace(/[<>:"\\|?*\x00-\x1f]/g, '_')
    .replace(/\s+/g, ' ').trim().slice(0, 140);
}

async function enqueue({ url, filename, referer, source }) {
  if (!/^https?:\/\//i.test(url || '')) return { ok: false };
  const result = await sendToApp({
    action: 'enqueue',
    url,
    filename: clean(filename),
    referer: referer || '',
    source_url: source || referer || '',
    cookies: await cookiesFor(url),
    media: false
  });
  if (result && result.ok) {
    browser.notifications.create({
      type: 'basic', iconUrl: browser.runtime.getURL('icons/icon48.png'),
      title: 'MyDM', message: `Queued: ${clean(filename) || new URL(url).hostname}`
    });
  }
  return result;
}

/* Capture downloads -------------------------------------------------- */
browser.downloads.onCreated.addListener(async (item) => {
  const { captureDownloads } = await browser.storage.local.get({ captureDownloads: true });
  if (!captureDownloads || !item || !/^https?:\/\//i.test(item.url || '')) return;
  const name = item.filename ? item.filename.split(/[\\/]/).pop() : '';
  const result = await enqueue({ url: item.url, filename: name, referer: item.referrer,
                                 source: item.referrer });
  if (result && result.ok) {
    try { await browser.downloads.cancel(item.id); await browser.downloads.erase({ id: item.id }); }
    catch (e) { /* already done */ }
  }
});

/* Network sniffing: media responses that never reach the DOM ---------- */
try {
  browser.webRequest.onHeadersReceived.addListener((details) => {
    if (!details.tabId || details.tabId < 0) return;
    const header = (details.responseHeaders || []).find(
      (h) => h.name && h.name.toLowerCase() === 'content-type');
    const type = header ? (header.value || '') : '';
    if (!/^(video|audio)\//i.test(type) && !/mpegurl|dash\+xml/i.test(type)) return;
    browser.tabs.sendMessage(details.tabId, {
      type: 'mediaDetected', url: details.url, contentType: type,
    }).catch(() => {});
  }, { urls: ['<all_urls>'] }, ['responseHeaders']);
} catch (e) { /* webRequest unavailable */ }

/* Messages from content script / popup -------------------------------- */
browser.runtime.onMessage.addListener(async (message, sender) => {
  if (!message || typeof message !== 'object') return Promise.resolve({ ok: false });
  if (message.type === 'download') {
    let filename = message.filename;
    if (!filename && message.title) {
      const ext = /\.(m3u8|mpd|mkv|webm|mp3)(\?|$)/i.test(message.url || '') ? 'mp4' : 'mp4';
      filename = clean(message.title) + '.' + ext;
    }
    const referer = (sender.tab && sender.tab.url) || message.pageUrl;
    return enqueue({ url: message.url, filename, referer, source: referer });
  }
  if (message.type === 'showFileInfo') {
    const referer = (sender.tab && sender.tab.url) || message.pageUrl;
    const filename = clean(message.title || '') + '.mp4';
    return postToApp('/file-info', {
      action: 'fileInfo', url: message.url, filename,
      title: message.title || '', mime: message.mime || '',
      referer: referer || '', source_url: referer || '',
      cookies: '', page_url: message.pageUrl || ''
    });
  }
  if (message.type === 'streamSizes') {
    const referer = (sender.tab && sender.tab.url) || '';
    return postToApp('/stream-sizes', {
      action: 'streamSizes', url: message.pageUrl || referer, referer });
  }
  if (message.type === 'probeSizes') {
    const referer = (sender.tab && sender.tab.url) || '';
    return postToApp('/probe', { action: 'probe', urls: message.urls || [], referer });
  }
  if (message.type === 'downloadAll') {
    const items = message.items || [];
    for (const item of items) {
      await enqueue({ url: item.url,
        filename: clean(item.title || '') + '.mp4',
        referer: item.pageUrl, source: item.pageUrl });
    }
    return { ok: true, count: items.length };
  }
  if (message.type === 'ping' || message.type === 'status') return pingApp();
  return Promise.resolve({ ok: false });
});

/* Context menu -------------------------------------------------------- */
browser.contextMenus.create({
  id: 'mydm-download', title: 'Download with MyDM',
  contexts: ['link', 'video', 'audio', 'selection', 'page', 'image']
});
browser.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== 'mydm-download') return;
  const url = info.linkUrl || info.srcUrl ||
    (info.selectionText && /^https?:\/\//i.test(info.selectionText.trim())
      ? info.selectionText.trim() : null) || (tab && tab.url);
  if (url) await enqueue({ url, filename: '', referer: tab && tab.url });
});
```

### `firefox_extension/content.js`

```javascript
/* MyDM content script.
 *
 * Mirrors the IDM flow: watch <video>/<audio> elements and media requests,
 * place a small "Download this video" button over the video, and when clicked
 * ask the desktop app to show its "Download File Info" dialog.
 */
(() => {
  'use strict';
  if (window.__mydm_content__) return;
  window.__mydm_content__ = true;

  // Some players use ".mp4/?token=" (a slash before the query string).
  const MEDIA_EXT = /\.(mp4|webm|mkv|mov|avi|flv|m4v|mp3|m4a|wav|ogg|m3u8|mpd|ts)\/?(\?|#|$)/i;
  const JS_VIDEO_URL = /(?:video_alt_url2|video_alt_url|video_url|video_hd_url|download_url)\s*:\s*(['"])(https?:\/\/.*?)\1/gi;
  const STREAM_HINT = /(m3u8|mpd|manifest|playlist|master\.|\.ts(\?|#|$))(?:\/|$|[?#])/i;
  const candidates = new Map();          // url -> {url, title, mime, element}
  const buttons = new Map();             // element -> button DOM node
  const sizes = new Map();               // url -> byte count
  const streamMeta = new Map();          // url -> {label, size, kind}
  let probeTimer = 0, metaRequested = false;
  let scanTimer = 0, renderTimer = 0, hidden = new WeakSet();
  let dragState = null;
  let streamActive = false;   // button only appears once media is playing/streamed
  let tipArmed = true, tipTimer = 0, tipHideTimer = 0;

  const hasRuntime = () => !!(window.chrome && chrome.runtime && chrome.runtime.sendMessage) ||
                           !!(window.browser && browser.runtime && browser.runtime.sendMessage);

  function sendMessage(message, callback) {
    if (window.browser && browser.runtime && browser.runtime.sendMessage) {
      browser.runtime.sendMessage(message).then((r) => callback && callback(r), () => callback && callback(null));
    } else if (window.chrome && chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime.sendMessage(message, (r) => callback && callback(r));
    } else if (callback) {
      callback(null);
    }
  }

  function guessMime(url) {
    if (/\.m3u8(\?|$)/i.test(url)) return 'application/vnd.apple.mpegurl';
    if (/\.mpd(\?|$)/i.test(url)) return 'application/dash+xml';
    if (/\.(webm|mkv|mov|avi|flv)(\?|$)/i.test(url)) return 'video/webm';
    if (/\.(mp3|m4a|wav|ogg)(\?|$)/i.test(url)) return 'audio/mpeg';
    return 'video/mp4';
  }

  function docTitle() {
    const og = document.querySelector('meta[property="og:title"]');
    let t = (og && og.content) || document.title || 'video';
    t = String(t).replace(/^\(\d+\)\s*/, '').replace(/[\r\n\t]+/g, ' ').trim();
    return t.slice(0, 120) || 'video';
  }

  function titleFor(el) {
    try {
      const holder = el.closest('article, [role="main"], .player, #player');
      const h = holder && holder.querySelector('h1, h2, [class*="title"]');
      if (h && h.textContent && h.textContent.trim()) return h.textContent.trim().slice(0, 120);
    } catch (e) { /* ignore */ }
    return docTitle();
  }

  function looksLikeMedia(url) {
    return MEDIA_EXT.test(url) || STREAM_HINT.test(url);
  }

  function addCandidate(rawUrl, title, mime, element) {
    try {
      if (!rawUrl || /^(blob:|data:|about:|javascript:)/i.test(rawUrl)) return;
      const u = new URL(rawUrl, location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
      if (!looksLikeMedia(u.href) && !(mime && /^(video|audio)\//.test(mime))) return;
      const key = u.href;
      const existing = candidates.get(key);
      if (existing) {
        if (element && !existing.element) existing.element = element;
        return;
      }
      candidates.set(key, { url: key, title: title || docTitle(),
                            mime: mime || guessMime(key), element: element || null });
      scheduleRender();
    } catch (e) { /* invalid URL */ }
  }

  /* ---------------------------------------------------------------- */
  /* IDM-style floating button                                         */
  /* ---------------------------------------------------------------- */
  const CSS = `
    #mydm-style{display:none}
    .mydm-vbtn{position:fixed;z-index:2147483647;display:flex;align-items:center;gap:3px;
      height:20px;padding:0 2px 0 5px;font:11px Arial,Helvetica,sans-serif;color:#123;
      background:linear-gradient(#fff,#d8e2f0);border:1px solid #93a4bd;border-radius:2px;
      box-shadow:0 1px 3px rgba(0,0,0,.35);cursor:default;white-space:nowrap}
    .mydm-vbtn .mydm-play{color:#1fbb4f;font-size:11px;line-height:1}
    .mydm-vbtn .mydm-label{color:#045;cursor:pointer}
    .mydm-vbtn .mydm-mini{border:1px solid #9aabc0;background:#eef3fa;color:#456;
      font:10px Arial;padding:0 3px;line-height:14px;height:15px;cursor:pointer;border-radius:2px}
    .mydm-vbtn .mydm-mini:hover{background:#fff}
    .mydm-vbtn .mydm-caret{font-size:9px;padding:0 2px}
    .mydm-tip{position:fixed;z-index:2147483647;background:#fff;border:1px solid #99a;
      color:#111;font:11px Arial;padding:5px 8px;border-radius:3px;box-shadow:0 2px 6px rgba(0,0,0,.3);
      pointer-events:none;display:none;max-width:280px;white-space:pre-line}
    .mydm-dd{position:fixed;z-index:2147483647;min-width:300px;max-width:420px;
      max-width:calc(100vw - 16px);max-height:calc(100vh - 16px);overflow-y:auto;
      background:#f5f6f8;border:1px solid #8899aa;border-radius:3px;box-shadow:0 3px 12px rgba(0,0,0,.45);
      font:11px Arial,Helvetica,sans-serif;color:#123;display:none;padding:3px}
    .mydm-dd .mydm-all{padding:4px 7px;cursor:pointer;border-bottom:1px solid #ccd4de}
    .mydm-dd .mydm-all:hover{background:#dce8f6}
    .mydm-dd .mydm-item{padding:4px 7px;cursor:pointer;display:flex;gap:6px}
    .mydm-dd .mydm-item:hover{background:#dce8f6}
    .mydm-dd .mydm-item span:first-child{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .mydm-dd .mydm-item span:last-child{color:#456}
    #mydm-toast{position:fixed;right:16px;bottom:16px;z-index:2147483647;padding:11px 15px;
      background:#3ddc84;color:#0b2a19;font:600 13px system-ui,sans-serif;border-radius:9px;
      box-shadow:0 8px 24px rgba(0,0,0,.5);opacity:0;transition:opacity .2s;pointer-events:none}
  `;

  function ensureStyle() {
    if (document.getElementById('mydm-style')) return;
    const style = document.createElement('style');
    style.id = 'mydm-style';
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  function bestCandidate(element) {
    let list = Array.from(candidates.values());
    if (element) {
      const owned = list.filter((c) => c.element === element);
      if (owned.length) list = owned;
    }
    return list.find((c) => /\.m3u8$|\.mpd$/i.test(c.url.split('?')[0]) === false) || list[0];
  }

  function ensureButton(element) {
    ensureStyle();
    let btn = buttons.get(element);
    if (btn && document.contains(btn)) return btn;
    btn = document.createElement('div');
    btn.className = 'mydm-vbtn';
    btn.innerHTML =
      '<span class="mydm-play">▶</span>' +
      '<span class="mydm-label">Download this video</span>' +
      '<button class="mydm-mini mydm-caret" title="Captured streams">▾</button>' +
      '<button class="mydm-mini mydm-info" title="Download options">i</button>' +
      '<button class="mydm-mini mydm-close" title="Hide">×</button>';
    (document.body || document.documentElement).appendChild(btn);
    btn.querySelector('.mydm-label').addEventListener('click', () => {
      if (btn._moved) { btn._moved = false; return; }
      showInfo(element);
    });
    btn.querySelector('.mydm-play').addEventListener('click', () => {
      if (btn._moved) { btn._moved = false; return; }
      showInfo(element);
    });
    btn.querySelector('.mydm-info').addEventListener('click', () => showInfo(element));
    btn.querySelector('.mydm-caret').addEventListener('click', (e) => {
      e.stopPropagation();
      toggleDropdown(element, btn);
    });
    btn.addEventListener('mousedown', (e) => {
      if (e.target.closest('.mydm-mini')) return;
      const rect = btn.getBoundingClientRect();
      dragState = { btn, sx: e.clientX, sy: e.clientY,
                    left: rect.left, top: rect.top, moved: false };
      e.preventDefault();
    });
    btn.querySelector('.mydm-close').addEventListener('click', (e) => {
      e.stopPropagation();
      hidden.add(element);
      btn.style.display = 'none';
      hideDropdown();
    });
    btn.addEventListener('mouseenter', () => {
      if (!tipArmed) return;
      clearTimeout(tipTimer);
      tipTimer = setTimeout(() => displayTooltip(btn, element), 400);
    });
    btn.addEventListener('mouseleave', () => {
      clearTimeout(tipTimer);
      hideTooltip();
      tipArmed = true;   // only re-arm after leaving and hovering again
    });
    btn._dropdown = null;
    buttons.set(element, btn);
    return btn;
  }

  function positionButton(element, btn) {
    if (btn && btn._pinned) return;   // user dragged it — keep their position
    if (!element || !element.isConnected) return;
    const rect = element.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 30) { btn.style.display = 'none'; return; }
    if (hidden.has(element)) { btn.style.display = 'none'; return; }
    btn.style.display = 'flex';
    btn.style.top = Math.max(0, Math.round(rect.top - 22)) + 'px';
    btn.style.left = Math.max(0, Math.round(rect.right - 172)) + 'px';
  }

  function scheduleRender() {
    if (renderTimer) return;
    renderTimer = setTimeout(() => {
      renderTimer = 0;
      render();
    }, 120);
    clearTimeout(probeTimer);
    probeTimer = setTimeout(probeSizes, 900);
  }

  function render() {
    if (!streamActive || !candidates.size) return;
    const media = Array.from(document.querySelectorAll('video,audio'));
    const targets = media.length ? media : [findPlayerElement()];
    targets.forEach((el) => {
      const candidate = bestCandidate(el);
      if (!candidate || hidden.has(el)) return;
      const btn = ensureButton(el);
      btn._candidate = candidate;
      positionButton(el, btn);
    });
    // Remove buttons whose element disappeared.
    buttons.forEach((btn, el) => {
      if (!el.isConnected || !candidates.size) { btn.remove(); buttons.delete(el); }
    });
  }

  function repositionAll() {
    buttons.forEach((btn, el) => positionButton(el, btn));
  }

  function toast(message) {
    try {
      let el = document.getElementById('mydm-toast');
      if (!el) {
        el = document.createElement('div');
        el.id = 'mydm-toast';
        (document.body || document.documentElement).appendChild(el);
      }
      el.textContent = message;
      el.style.opacity = '1';
      clearTimeout(el.__timer);
      el.__timer = setTimeout(() => { el.style.opacity = '0'; }, 2800);
    } catch (e) { /* ignore */ }
  }

  function formatBytes(bytes) {
    if (!bytes || bytes < 0) return '?';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0, value = bytes;
    while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
    return `${i === 0 ? value.toFixed(0) : value.toFixed(2)} ${units[i]}`;
  }

  function shorten(text, max = 52) {
    const value = String(text || 'Untitled');
    return value.length > max ? value.slice(0, max - 3) + '...' : value;
  }

  function fileKind(url, mime) {
    if (/\.m3u8(\?|$)/i.test(url) || /mpegurl/i.test(mime || '')) return 'M3U8';
    if (/\.mpd(\?|$)/i.test(url) || /dash/i.test(mime || '')) return 'MPD';
    const ext = (url.split('?')[0].match(/\.(mp4|webm|mkv|mov|mp3|m4a|flac|ogg)(\/|$)/i) || [])[1];
    return (ext || (mime || '').replace(/^video\//i, '') || 'media').toUpperCase();
  }

  function requestStreamMeta() {
    if (metaRequested || !hasRuntime()) return;
    metaRequested = true;
    sendMessage({ type: 'streamSizes', pageUrl: location.href }, (response) => {
      if (!response || !response.ok || !Array.isArray(response.items)) return;
      response.items.forEach((item) => {
        if (!item.url) return;
        streamMeta.set(item.url, item);
        if (item.size > 0) sizes.set(item.url, item.size);
      });
      scheduleRender();
    });
  }

  function probeSizes() {
    requestStreamMeta();
    const urls = Array.from(candidates.keys()).filter((u) => !sizes.has(u));
    if (!urls.length || !hasRuntime()) return;
    sendMessage({ type: 'probeSizes', urls }, (response) => {
      if (!response || !response.ok || !response.sizes) return;
      Object.entries(response.sizes).forEach(([url, size]) => {
        if (size > 0) sizes.set(url, size);
      });
      const tooltip = document.querySelector('.mydm-tip');
      if (tooltip && tooltip._element && tooltip.style.display === 'block') {
        displayTooltip(null, tooltip._element);
      }
      const dd = document.querySelector('.mydm-dd');
      if (dd && dd._element) renderDropdown(dd._element, buttons.get(dd._element));
    });
  }

  function tooltipText(element) {
    const list = Array.from(candidates.values());
    const owned = element ? list.filter((c) => c.element === element) : [];
    const items = owned.length ? owned : list;
    const first = items[0];
    if (!first) return 'Download this video with MyDM';
    const header = 'Download this video with MyDM';
    if (items.length === 1) {
      const metaInfo = streamMeta.get(first.url);
      const kind = metaInfo ? `${metaInfo.label} (${metaInfo.kind})` : fileKind(first.url, first.mime);
      const size = sizes.get(first.url);
      return `${header}\n${shorten(first.title, 44)}\n${kind}${size ? ', ' + formatBytes(size) : ''}`;
    }
    const kinds = {};
    items.forEach((c) => {
      const k = fileKind(c.url, c.mime);
      kinds[k] = (kinds[k] || 0) + 1;
    });
    const summary = Object.entries(kinds).map(([k, n]) => `${n} ${k} file${n > 1 ? 's' : ''}`).join(', ');
    return `${header}\n(${summary})`;
  }

  function displayTooltip(btn, element) {
    tipArmed = false;
    clearTimeout(tipHideTimer);
    let tip = document.querySelector('.mydm-tip');
    if (!tip) {
      tip = document.createElement('div');
      tip.className = 'mydm-tip';
      (document.body || document.documentElement).appendChild(tip);
    }
    tip.textContent = tooltipText(element);
    tip._element = element;
    const rect = (btn || buttons.get(element)).getBoundingClientRect();
    tip.style.display = 'block';
    tip.style.left = Math.max(0, Math.round(rect.left)) + 'px';
    const top = Math.round(rect.top - tip.offsetHeight - 5);
    tip.style.top = Math.max(0, top) + 'px';
    tipHideTimer = setTimeout(hideTooltip, 4000);
  }

  function hideTooltip() {
    clearTimeout(tipHideTimer);
    const tip = document.querySelector('.mydm-tip');
    if (tip) tip.style.display = 'none';
  }

  function hideDropdown() {
    const dd = document.querySelector('.mydm-dd');
    if (dd) dd.style.display = 'none';
  }

  function toggleDropdown(element, btn) {
    let dd = document.querySelector('.mydm-dd');
    if (dd && dd.style.display === 'block' && dd._element === element) {
      hideDropdown();
      return;
    }
    renderDropdown(element, btn);
    dd = document.querySelector('.mydm-dd');
    if (!dd) return;
    dd._element = element;
    const rect = btn.getBoundingClientRect();
    dd.style.display = 'block';
    const maxLeft = Math.max(4, window.innerWidth - dd.offsetWidth - 8);
    const maxTop = Math.max(4, window.innerHeight - dd.offsetHeight - 8);
    dd.style.left = Math.min(Math.max(0, Math.round(rect.left)), maxLeft) + 'px';
    dd.style.top = Math.min(Math.round(rect.bottom + 3), maxTop) + 'px';
  }

  function renderDropdown(element, btn) {
    let dd = document.querySelector('.mydm-dd');
    if (!dd) {
      dd = document.createElement('div');
      dd.className = 'mydm-dd';
      (document.body || document.documentElement).appendChild(dd);
    }
    dd._element = element;
    dd.textContent = '';
    const list = Array.from(candidates.values());
    const all = document.createElement('div');
    all.className = 'mydm-all';
    all.textContent = 'Download all';
    all.addEventListener('click', () => {
      hideDropdown();
      sendMessage({ type: 'downloadAll', items: list.map((c) => ({
        url: c.url, title: c.title, mime: c.mime, pageUrl: location.href,
      })) }, () => toast(`Queued ${list.length} file(s)`));
    });
    dd.appendChild(all);
    list.slice(0, 20).forEach((candidate) => {
      const row = document.createElement('div');
      row.className = 'mydm-item';
      const name = document.createElement('span');
      const full = candidate.title || 'Untitled';
      name.textContent = shorten(full, 52);
      name.title = full;
      const meta = document.createElement('span');
      const metaInfo = streamMeta.get(candidate.url);
      const label = metaInfo ? `${metaInfo.label} · ${metaInfo.kind}` : fileKind(candidate.url, candidate.mime);
      meta.textContent = `${label}${
        sizes.get(candidate.url) ? ', ' + formatBytes(sizes.get(candidate.url)) : ''}`;
      row.appendChild(name);
      row.appendChild(meta);
      row.addEventListener('click', () => {
        hideDropdown();
        sendMessage({ type: 'showFileInfo', url: candidate.url, title: candidate.title,
                      mime: candidate.mime, pageUrl: location.href }, (resp) => {
          toast(resp && resp.ok ? 'Opened Download File Info' : 'App offline');
        });
      });
      dd.appendChild(row);
    });
  }

  function showInfo(element) {
    const btn = buttons.get(element);
    const candidate = (btn && btn._candidate) || bestCandidate(element);
    if (!candidate) return;
    if (!hasRuntime()) { toast('Extension bridge unavailable'); return; }
    sendMessage({
      type: 'showFileInfo',
      url: candidate.url,
      title: candidate.title,
      mime: candidate.mime,
      pageUrl: location.href
    }, (resp) => {
      toast(resp && resp.ok ? 'Opened Download File Info' :
        'App offline — start MyDM');
    });
  }

  /* ---------------------------------------------------------------- */
  /* JS player detection (Kaltura / JW / video.js)                     */
  /* ---------------------------------------------------------------- */
  function findPlayerElement() {
    const selectors = ['#kt_player', '.kt-player', '#player', '.player',
                       '.video-holder', '.player-wrap', '.fp-player',
                       'video', 'audio'];
    for (const selector of selectors) {
      try {
        const el = document.querySelector(selector);
        if (el && el.getBoundingClientRect().width > 100) return el;
      } catch (e) { /* ignore */ }
    }
    return document.body || document.documentElement;
  }

  function scanScripts() {
    let text = '';
    try {
      text = Array.from(document.scripts).map((s) => s.textContent || '').join('\n');
    } catch (e) { /* ignore */ }
    const player = findPlayerElement();
    // Player configs put media URLs in quoted strings (video_url, sources,
    // file, src, ...).  Rather than hard-code every player's schema, inspect
    // every quoted HTTP URL in inline scripts and keep the media-looking ones.
    const quoted = /(['"])(https?:\/\/[^'"\s]+)\1/g;
    let match, count = 0;
    JS_VIDEO_URL.lastIndex = 0;
    while ((match = JS_VIDEO_URL.exec(text)) && count < 150) {
      const url = match[2].replace(/\\\//g, '/').replace(/\\u0026/g, '&').replace(/&amp;/g, '&');
      addCandidate(url, docTitle(), guessMime(url), player);
      count++;
    }
    while ((match = quoted.exec(text)) && count < 150) {
      const url = match[2].replace(/\\\//g, '/').replace(/\\u0026/g, '&').replace(/&amp;/g, '&');
      if (!looksLikeMedia(url)) continue;
      addCandidate(url, docTitle(), guessMime(url), player);
      count++;
    }
  }

  /* ---------------------------------------------------------------- */
  /* media element detection                                           */
  /* ---------------------------------------------------------------- */
  function scan(root) {
    // IDM only lists the stream actually playing: media URLs come from the
    // <video> element and network sniffing, not from all quality variants
    // declared in the page scripts.  A quality switch adds the new URL here.
    const scope = root || document;
    let media = [];
    try {
      media = Array.prototype.slice.call(scope.querySelectorAll('video,audio,source'));
    } catch (e) { /* ignore */ }
    if (scope.tagName && /^(VIDEO|AUDIO|SOURCE)$/i.test(scope.tagName)) media.push(scope);
    media.forEach((el) => {
      try {
        const url = el.currentSrc || el.src || '';
        if (url && !/^blob:/i.test(url)) {
          const owner = el.tagName === 'SOURCE' ? (el.parentElement || el) : el;
          addCandidate(url, titleFor(owner), owner.tagName, owner);
        }
        if (el.tagName !== 'SOURCE' && (el.readyState >= 2 || !el.paused)) {
          streamActive = true;
        }
        if (!el.__mydmBound && el.tagName !== 'SOURCE') {
          el.__mydmBound = true;
          ['loadedmetadata', 'canplay', 'play', 'playing', 'emptied'].forEach((evt) => {
            el.addEventListener(evt, () => {
              if (evt === 'play' || evt === 'playing') streamActive = true;
              const u = el.currentSrc || el.src;
              if (u && !/^blob:/i.test(u)) addCandidate(u, titleFor(el), el.tagName, el);
              scheduleRender();
            }, true);
          });
        }
      } catch (e) { /* ignore */ }
    });
  }

  function requestScan() {
    if (scanTimer) return;
    scanTimer = setTimeout(() => { scanTimer = 0; scan(document); }, 200);
  }

  try {
    const observer = new MutationObserver((mutations) => {
      let hit = false;
      for (const m of mutations) {
        if (m.type === 'attributes' && m.target && /^(VIDEO|AUDIO|SOURCE)$/i.test(m.target.tagName)) hit = true;
        (m.addedNodes || []).forEach((node) => {
          if (node.nodeType === 1) {
            if (/^(VIDEO|AUDIO|SOURCE)$/i.test(node.tagName) ||
                (node.querySelector && node.querySelector('video,audio,source'))) hit = true;
          }
        });
      }
      if (hit) requestScan();
    });
    observer.observe(document.documentElement || document, {
      childList: true, subtree: true,
      attributes: true, attributeFilter: ['src', 'data-src', 'currentSrc']
    });
  } catch (e) { /* ignore */ }

  /* Watch network requests for manifests/direct media (HLS, DASH, MP4). */
  try {
    const origFetch = window.fetch;
    if (typeof origFetch === 'function') {
      window.fetch = function (input) {
        try {
          const u = typeof input === 'string' ? input : (input && input.url);
          if (u && looksLikeMedia(u)) addCandidate(u, docTitle());
        } catch (e) { /* ignore */ }
        return origFetch.apply(this, arguments);
      };
    }
    const origOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      try { if (url && looksLikeMedia(url)) addCandidate(url, docTitle()); } catch (e) { /* ignore */ }
      return origOpen.apply(this, arguments);
    };
  } catch (e) { /* ignore */ }

  // Background webRequest sniffing can hand us media URLs that never appear
  // in the DOM (MSE/blob players, XHR-delivered manifests).
  try {
    const runtime = (window.browser && browser.runtime) ||
                    (window.chrome && chrome.runtime) || null;
    if (runtime && runtime.onMessage) {
      runtime.onMessage.addListener((message) => {
        if (message && message.type === 'mediaDetected' && message.url) {
          streamActive = true;   // a real network media stream was observed
          addCandidate(message.url, message.title || docTitle(),
                       message.contentType || guessMime(message.url), findPlayerElement());
          scheduleRender();
        }
      });
    }
  } catch (e) { /* ignore */ }

  document.addEventListener('mousemove', (event) => {
    if (!dragState) return;
    const dx = event.clientX - dragState.sx;
    const dy = event.clientY - dragState.sy;
    if (Math.abs(dx) + Math.abs(dy) > 3) dragState.moved = true;
    dragState.btn.style.left = Math.max(0, Math.round(dragState.left + dx)) + 'px';
    dragState.btn.style.top = Math.max(0, Math.round(dragState.top + dy)) + 'px';
    dragState.btn._pinned = true;
  });
  document.addEventListener('mouseup', () => {
    if (!dragState) return;
    dragState.btn._moved = dragState.moved;
    dragState = null;
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('.mydm-dd') && !event.target.closest('.mydm-vbtn')) {
      hideDropdown();
    }
  });

  window.addEventListener('scroll', repositionAll, true);
  window.addEventListener('resize', repositionAll);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => { scan(document); }, { once: true });
  } else {
    scan(document);
  }
  setInterval(() => { scan(document); repositionAll(); }, 2000);
})();
```

### `firefox_extension/manifest.json`

```json
{
  "manifest_version": 2,
  "name": "MyDM Integration (Firefox)",
  "short_name": "MyDM",
  "version": "1.0.0",
  "description": "Captures Firefox downloads and detects streaming video, sending them to the MyDM desktop app.",
  "permissions": [
    "downloads",
    "webRequest",
    "cookies",
    "contextMenus",
    "storage",
    "nativeMessaging",
    "<all_urls>",
    "http://127.0.0.1/*"
  ],
  "background": { "scripts": ["background.js"] },
  "content_scripts": [
    {
      "matches": ["http://*/*", "https://*/*", "file:///*"],
      "js": ["content.js"],
      "run_at": "document_start",
      "all_frames": true
    }
  ],
  "browser_action": {
    "default_popup": "popup.html",
    "default_icon": "icons/icon48.png"
  },
  "icons": {
    "16": "icons/icon16.png",
    "48": "icons/icon48.png",
    "128": "icons/icon128.png"
  },
  "applications": {
    "gecko": {
      "id": "mydm@example.com",
      "strict_min_version": "109.0"
    }
  }
}
```

### `firefox_extension/popup.html`

```html
<!doctype html>
<html><head><meta charset="utf-8"><style>
body{width:270px;font:13px/1.4 system-ui,sans-serif;margin:0;color:#e7ebf0;background:#171d26}
header{display:flex;align-items:center;gap:9px;padding:12px 14px;background:#222b38}
header img{width:28px;height:28px} main{padding:12px 14px}
.status{padding:8px 10px;border-radius:8px;margin-bottom:10px;background:#2a3341}
.status.on{background:#173a29;color:#6ff0a6}.status.off{background:#3a2020;color:#ff9b9b}
.row{display:flex;align-items:center;gap:8px;margin:9px 0}
button{border:0;border-radius:7px;background:#3ddc84;color:#0b2a19;font-weight:700;
padding:8px 10px;cursor:pointer;width:100%}
small{color:#8d9aab;display:block;margin-top:10px}
</style></head><body>
<header><img src="icons/icon48.png"><b>MyDM</b></header>
<main><div id="status" class="status">Checking app…</div>
<label class="row"><input type="checkbox" id="capture" checked> Capture downloads</label>
<button id="addpage">Download current page</button>
<small id="appurl"></small></main>
<script src="popup.js"></script></body></html>
```

### `firefox_extension/popup.js`

```javascript
document.addEventListener('DOMContentLoaded', async () => {
  const status = document.getElementById('status');
  const capture = document.getElementById('capture');
  const state = await browser.storage.local.get({
    appUrl: 'http://127.0.0.1:20260', captureDownloads: true
  });
  capture.checked = state.captureDownloads;
  document.getElementById('appurl').textContent = 'Engine: ' + state.appUrl;
  capture.addEventListener('change', () =>
    browser.storage.local.set({ captureDownloads: capture.checked }));

  const reply = await browser.runtime.sendMessage({ type: 'status' });
  status.textContent = reply && reply.ok ? '● Desktop app is running' : '● Desktop app is OFFLINE';
  status.className = 'status ' + (reply && reply.ok ? 'on' : 'off');

  document.getElementById('addpage').addEventListener('click', async () => {
    const tabs = await browser.tabs.query({ active: true, currentWindow: true });
    const tab = tabs[0];
    if (!tab || !/^https?:/.test(tab.url || '')) return;
    const result = await browser.runtime.sendMessage({
      type: 'download', url: tab.url, title: tab.title || 'page', pageUrl: tab.url
    });
    status.textContent = result && result.ok ? '● Queued in desktop app' : '● Could not queue';
  });
});
```

### `native_host/__init__.py`

```python
"""Chromium native messaging host (optional IDM-style bridge)."""
```

### `native_host/host.py`

```python
"""Native messaging host for the MyDM Chromium extension.

Chrome/Edge start this process and exchange length-prefixed JSON over stdio.
Every request is forwarded to the desktop app's local IPC server so both
transport paths (native messaging and direct HTTP) share one download engine.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import urllib.request

CONFIG_PATH = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "MyDM", "config.json",
)


def app_url() -> str:
    port = 20260
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            port = json.load(fh).get("port", port)
    except Exception:
        pass
    return f"http://127.0.0.1:{port}"


def read_message():
    raw = sys.stdin.buffer.read(4)
    if not raw:
        return None
    (length,) = struct.unpack("<I", raw)
    if length <= 0 or length > 4 * 1024 * 1024:
        raise ValueError("invalid message length")
    data = b""
    while len(data) < length:
        piece = sys.stdin.buffer.read(length - len(data))
        if not piece:
            break
        data += piece
    return json.loads(data.decode("utf-8"))


def write_message(obj: dict) -> None:
    data = json.dumps(obj).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


def post(path: str, body: dict) -> dict:
    request = urllib.request.Request(
        app_url() + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def get(path: str) -> dict:
    with urllib.request.urlopen(app_url() + path, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    while True:
        try:
            message = read_message()
        except Exception:
            break
        if message is None:
            break
        msg_id = message.get("id")
        try:
            action = message.get("action")
            if action == "ping":
                result = {"ok": True, "name": "MyDM"}
            elif action == "enqueue":
                body = {k: message.get(k) for k in
                        ("url", "filename", "referer", "cookies", "headers")}
                answer = post("/enqueue", body)
                result = {
                    "ok": bool(answer.get("ok")),
                    "taskId": answer.get("id"),
                    "filename": answer.get("filename"),
                    "error": answer.get("error"),
                }
            elif action == "streamSizes":
                result = {"ok": True, **post("/stream-sizes", {
                    "url": message.get("url") or "",
                    "referer": message.get("referer") or "",
                })}
            elif action == "probe":
                result = {"ok": True, **post("/probe", {
                    "urls": message.get("urls") or [],
                    "referer": message.get("referer") or "",
                })}
            elif action == "fileInfo":
                body = {k: message.get(k) for k in
                        ("url", "filename", "title", "mime", "referer", "cookies",
                         "source_url", "page_url")}
                answer = post("/file-info", body)
                result = {"ok": bool(answer.get("ok"))}
            elif action == "status":
                result = {"ok": True, **get("/status")}
            else:
                result = {"ok": False, "error": "unknown action"}
        except Exception as exc:  # noqa: BLE001 - report errors to the extension
            result = {"ok": False, "error": str(exc)}
        result["id"] = msg_id
        write_message(result)


if __name__ == "__main__":
    main()
```

### `native_host/install.py`

```python
"""Install the MyDM native messaging host for Chrome and Edge on Windows.

Usage:
    python native_host/install.py <EXTENSION_ID>

Find EXTENSION_ID by loading extension/ as an unpacked extension at
chrome://extensions (Developer mode -> Load unpacked). It is the 32-character
id shown on the card, e.g. abcdefghijklmnopabcdefghijklmnop.
"""

from __future__ import annotations

import json
import os
import sys

HOST = "com.mydm.host"
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
HOST_SCRIPT = os.path.join(HERE, "host.py")
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                          "MyDM")
MANIFEST_PATH = os.path.join(CONFIG_DIR, HOST + ".json")


def python_launcher() -> str:
    """Prefer pythonw.exe so no console window flashes when Chrome starts the host."""
    executable = sys.executable
    windowed = os.path.join(os.path.dirname(executable), "pythonw.exe")
    return windowed if os.path.exists(windowed) else executable


def write_manifest(extension_id: str) -> None:
    chromium_origin = f"chrome-extension://{extension_id.lower()}/"
    origins = [chromium_origin]
    if len(sys.argv) > 2 and sys.argv[2].startswith("moz-extension://"):
        origins.append(sys.argv[2].rstrip("/") + "/")
    manifest = {
        "name": HOST,
        "description": "MyDM native messaging host",
        "path": f'"{python_launcher()}" "{HOST_SCRIPT}"',
        "type": "stdio",
        "allowed_origins": origins,
    }
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    print("Wrote", MANIFEST_PATH)


def register() -> None:
    try:
        import winreg  # noqa: PLC0415 - Windows only
    except ImportError:
        print("Native host registration is Windows-only.")
        return
    keys = [
        r"Software\Google\Chrome\NativeMessagingHosts",
        r"Software\Microsoft\Edge\NativeMessagingHosts",
        r"Software\Mozilla\NativeMessagingHosts",
    ]
    for base in keys:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + "\\" + HOST) as key:
                winreg.SetValue(key, "", winreg.REG_SZ, MANIFEST_PATH)
            print("Registered:", base + "\\" + HOST)
        except OSError as exc:
            print("Could not register", base, "-", exc)


def main() -> None:
    if len(sys.argv) < 2 or len(sys.argv[1].strip()) != 32:
        print(__doc__)
        print("Optional: python install.py <CHROME_ID> <FIREFOX_MOZ_EXTENSION_ORIGIN>")
        sys.exit(1)
    extension_id = sys.argv[1].strip()
    if any(c not in "abcdefghijklmnop" for c in extension_id.lower()):
        print("Extension IDs only contain the letters a-p.")
        sys.exit(1)
    write_manifest(extension_id)
    register()
    print("\nDone. Restart Chrome/Edge, then reload the extension.")
    print("The extension will now use native messaging (with HTTP IPC as fallback).")


if __name__ == "__main__":
    main()
```

### `native_host/uninstall.py`

```python
"""Remove the MyDM native messaging host registry keys and manifest."""

import os
import shutil

HOST = "com.mydm.host"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                          "MyDM")
MANIFEST_PATH = os.path.join(CONFIG_DIR, HOST + ".json")


def main() -> None:
    try:
        import winreg
        for base in (r"Software\Google\Chrome\NativeMessagingHosts",
                     r"Software\Microsoft\Edge\NativeMessagingHosts",
                     r"Software\Mozilla\NativeMessagingHosts"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + "\\" + HOST)
                print("Removed:", base + "\\" + HOST)
            except OSError:
                pass
    except ImportError:
        pass
    if os.path.exists(MANIFEST_PATH):
        os.remove(MANIFEST_PATH)
        print("Removed manifest:", MANIFEST_PATH)
    print("Native host uninstalled. You can also just delete this folder.")


if __name__ == "__main__":
    main()
```

### `tests/test_engine.py`

```python
"""Run with: python -m unittest discover -s tests -v"""

import os
import shutil
import tempfile
import time
import unittest

from core import DownloadEngine
from core.utils import filename_from_content_disposition
from tiny_http_server import PAYLOAD, TinyServer


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mydm-test-")
        self.state = os.path.join(self.tmp, "state.sqlite3")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wait(self, task, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if task.status in ("completed", "error", "canceled"):
                return
            time.sleep(0.05)
        self.fail("download timed out")

    def test_segmented_download(self):
        with TinyServer() as server:
            engine = DownloadEngine(self.tmp, threads=4, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url)
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            self.assertTrue(task.support_range)
            self.assertEqual(len(task.segments), 4)
            path = os.path.join(self.tmp, "sample.bin")
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
            engine.shutdown()

    def test_pause_resume(self):
        with TinyServer(delay=0.01) as server:
            engine = DownloadEngine(self.tmp, threads=4, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url)
            deadline = time.time() + 5
            while task.downloaded == 0 and time.time() < deadline:
                time.sleep(0.01)
            task.pause()
            self.assertEqual(task.status, "paused")
            time.sleep(0.4)
            settled = task.downloaded
            time.sleep(0.4)
            self.assertEqual(task.downloaded, settled)
            task.resume()
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            engine.shutdown()

    def test_chunk_files_and_merge(self):
        with TinyServer(delay=0.01) as server:
            engine = DownloadEngine(self.tmp, threads=3, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url, filename="chunks.bin")
            deadline = time.time() + 5
            while task.downloaded == 0 and time.time() < deadline:
                time.sleep(0.02)
            chunk_dir = os.path.join(self.tmp, ".mydm-parts", task.id)
            self.assertTrue(os.path.isdir(chunk_dir))
            self.assertGreater(len(os.listdir(chunk_dir)), 0)
            self._wait(task)
            self.assertEqual(task.status, "completed", task.error)
            self.assertFalse(os.path.exists(chunk_dir))
            with open(os.path.join(self.tmp, "chunks.bin"), "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
            engine.shutdown()

    def test_jobs_survive_engine_shutdown(self):
        with TinyServer(delay=0.02) as server:
            engine = DownloadEngine(self.tmp, threads=2, max_concurrent=1,
                                    state_path=self.state)
            first = engine.add(server.url, filename="persist.bin")
            deadline = time.time() + 5
            while first.downloaded == 0 and time.time() < deadline:
                time.sleep(0.02)
            engine.shutdown()

            restarted = DownloadEngine(self.tmp, threads=2, max_concurrent=1,
                                       state_path=self.state)
            self.assertEqual(len(restarted.tasks), 1)
            restored = restarted.tasks[0]
            self.assertEqual(restored.filename, "persist.bin")
            self.assertEqual(restored.status, "paused")
            restored.resume()
            self._wait(restored)
            self.assertEqual(restored.status, "completed", restored.error)
            with open(os.path.join(self.tmp, "persist.bin"), "rb") as fh:
                self.assertEqual(fh.read(), PAYLOAD)
            restarted.shutdown()

    def test_content_disposition_filename(self):
        self.assertEqual(
            filename_from_content_disposition('attachment; filename="my file.zip"'),
            "my file.zip",
        )
        self.assertEqual(
            filename_from_content_disposition(
                "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9.pdf"),
            "r" + chr(0xE9) + "sum" + chr(0xE9) + ".pdf",
        )

    def test_filename_pipeline(self):
        from core.utils import resolve_filename
        self.assertEqual(
            resolve_filename(content_disposition="attachment; filename*=UTF-8''%E6%97%A5%E6%9C%AC.pdf",
                             final_url="https://cdn.example.com/dl?id=7"),
            chr(0x65E5) + chr(0x672C) + ".pdf",
        )
        self.assertEqual(
            resolve_filename(final_url="https://cdn.example.com/", 
                             original_url="https://x.test/",
                             content_type="application/pdf"),
            "download.pdf",
        )
        self.assertEqual(
            resolve_filename(final_url="https://cdn.test/path/report", 
                             content_type="text/csv"),
            "report.csv",
        )

    def test_persistence_and_recovery(self):
        with TinyServer(delay=0.02) as server:
            engine = DownloadEngine(self.tmp, threads=2, max_concurrent=1,
                                    state_path=self.state)
            task = engine.add(server.url, filename="recover.bin")
            deadline = time.time() + 5
            while task.downloaded == 0 and time.time() < deadline:
                time.sleep(0.01)
            job = engine.store.get_job(task.id)
            self.assertIsNotNone(job)
            self.assertEqual(job["filename"], "recover.bin")
            deadline = time.time() + 5
            while not engine.store.list_segments(task.id) and time.time() < deadline:
                time.sleep(0.05)
            self.assertGreater(len(engine.store.list_segments(task.id)), 0)
            task.cancel()
            engine.shutdown()


if __name__ == "__main__":
    unittest.main()
```

### `tests/test_features.py`

```python
"""Tests for the blueprint-driven features: limiter, categories, media, splitting."""

import os
import sys
import tempfile
import time
import unittest

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from core import CategoryRouter, DownloadTask, RateLimiter, Segment, TokenBucket
from core.media import parse_m3u8, parse_mpd
from core.utils import unique_path


class FeatureTests(unittest.TestCase):
    def test_token_bucket_throttles(self):
        bucket = TokenBucket(1000)
        start = time.monotonic()
        for _ in range(3):
            bucket.acquire(500)
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.4)

    def test_rate_limiter_global_and_job(self):
        limiter = RateLimiter(2000)
        limiter.set_job("job1", 1000)
        start = time.monotonic()
        limiter.acquire("job1", 1000)
        limiter.acquire("job1", 1000)
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.4)

    def test_categories(self):
        router = CategoryRouter(r"C:\Downloads")
        name, folder = router.route("song.mp3", "https://music.example.com/a", "audio/mpeg")
        self.assertEqual(name, "Music")
        self.assertTrue(folder.endswith("Music"))
        name, folder = router.route("archive.tar.gz", "https://x.test/a", "application/gzip")
        self.assertEqual(name, "Archives")
        name, folder = router.route("unknown.xyz", "https://x.test/a", "application/octet-stream")
        self.assertEqual(name, "General")
        self.assertIsNone(folder)

    def test_unique_path_multipart_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "archive.tar.gz")
            open(path, "wb").close()
            result = unique_path(path)
            self.assertEqual(os.path.basename(result), "archive (1).tar.gz")

    def test_m3u8_master_and_media(self):
        master = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360
low/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1920x1080
high/playlist.m3u8
"""
        parsed = parse_m3u8(master, "https://cdn.test/v/master.m3u8")
        self.assertEqual(parsed["type"], "master")
        self.assertEqual(parsed["variants"][0]["bandwidth"], 2500000)
        self.assertEqual(parsed["variants"][0]["url"],
                         "https://cdn.test/v/high/playlist.m3u8")

        media = """#EXTM3U
#EXT-X-KEY:METHOD=AES-128,URI="key.bin"
#EXTINF:10,
seg0.ts
#EXTINF:10,
/absolute/seg1.ts
"""
        parsed = parse_m3u8(media, "https://cdn.test/v/playlist.m3u8")
        self.assertEqual(parsed["type"], "media")
        self.assertEqual(parsed["segments"],
                         ["https://cdn.test/v/seg0.ts", "https://cdn.test/absolute/seg1.ts"])
        self.assertEqual(parsed["keys"][0]["uri"], "https://cdn.test/v/key.bin")

    def test_mpd_segment_list(self):
        mpd = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static">
 <Period duration="PT4S">
  <AdaptationSet>
   <Representation bandwidth="1000000" mimeType="video/mp4">
    <BaseURL>video/</BaseURL>
    <SegmentList>
      <SegmentURL media="1.m4s"/><SegmentURL media="2.m4s"/>
    </SegmentList>
   </Representation>
  </AdaptationSet>
 </Period>
</MPD>"""
        segments = parse_mpd(mpd, "https://dash.test/manifest.mpd")
        self.assertEqual(segments, ["https://dash.test/video/1.m4s",
                                    "https://dash.test/video/2.m4s"])

    def test_dynamic_midpoint_split(self):
        task = DownloadTask("https://example.test/big.bin", tempfile.gettempdir(),
                            threads=4)
        task.segments = [Segment(0, 0, 8_000_000, current=0, status="active")]
        task._active_count = 1
        remainder = task._split_largest()
        self.assertIsNotNone(remainder)
        self.assertEqual(task.segments[0].end, remainder.start - 1)
        self.assertGreaterEqual(remainder.remaining, 1_000_000)
        self.assertEqual(len(task.segments), 2)

    def test_referer_derivation(self):
        cases = {
            "https://vcdn.porndd.com/remote_control.php?file=x": "https://porndd.com/",
            "https://cdn.example.co.uk/video/a.mp4": "https://example.co.uk/",
            "https://example.com/a.mp4": None,
            "https://127.0.0.1:8000/a.mp4": None,
        }
        for url, expected in cases.items():
            task = DownloadTask(url, tempfile.gettempdir())
            task._ensure_referer()
            self.assertEqual(task.headers.get("Referer"), expected, url)
        explicit = DownloadTask("https://vcdn.porndd.com/a.mp4", tempfile.gettempdir(),
                                headers={"Referer": "https://page.test/"})
        explicit._ensure_referer()
        self.assertEqual(explicit.headers["Referer"], "https://page.test/")

    def test_magic_byte_sniffing(self):
        from core.utils import sniff_extension
        self.assertEqual(sniff_extension(b"%PDF-1.7..."), ".pdf")
        self.assertEqual(sniff_extension(b"\x00\x00\x00\x18ftypisom"), ".mp4")
        self.assertEqual(sniff_extension(b"PK\x03\x04xxx"), ".zip")
        self.assertEqual(sniff_extension(b"no clue"), "")

    def test_refusal_classification(self):
        from core import DownloadTask, Segment
        task = DownloadTask('https://example.test/a.bin', tempfile.gettempdir())
        task.segments = [Segment(0, 0, 1000, status='active')]
        task._last_data_at = time.time()
        self.assertEqual(task._classify_refusal(), 'busy')
        task._last_data_at = 0
        task.segments[0].status = 'pending'
        self.assertEqual(task._classify_refusal(), 'expired')

    def test_backoff_jitter_bounds(self):
        from core import DownloadTask
        for attempt in range(6):
            delay = DownloadTask._backoff_delay(attempt)
            self.assertGreaterEqual(delay, 0)
            self.assertLessEqual(delay, 30.0)

    def test_refresh_url_keeps_state(self):
        task = DownloadTask("https://old.test/file", tempfile.gettempdir())
        task.segments = [Segment(0, 0, 1000, current=400, downloaded=400)]
        task.refresh_url("https://new-signed.test/file", {"Cookie": "token=abc"})
        self.assertEqual(task.url, "https://new-signed.test/file")
        self.assertEqual(task.segments[0].downloaded, 400)
        self.assertEqual(task.headers["Cookie"], "token=abc")


if __name__ == "__main__":
    unittest.main()
```

### `tests/test_linkrefresh.py`

```python
"""Expired-link refresh: page discovery, fingerprint matching, end-to-end retry."""

import base64
import functools
import http.server
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys
sys.path.insert(0, PROJECT)

from core import DownloadEngine
from core.linkrefresh import decode_token, discover_links, fingerprint, rank_links

HASH = "abc123deadbeef"
TOKEN = base64.urlsafe_b64encode(
    f"{HASH}|1795055994|1455000|site.test|1||signature".encode()
).decode().rstrip("=")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    payload = b"REFRESHED-FILE-CONTENT-" * 20000

    def log_message(self, *_):
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/expired":
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.send_header("X-Edge-Auth-Status", "denied")
            self.end_headers()
            return
        if parsed.path == "/page":
            body = ("<script>video_url: '" + self.server.file_url + "'</script>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/file":
            import re
            rng = self.headers.get("Range")
            start, end = 0, len(self.payload) - 1
            status = 200
            if rng:
                m = re.match(r"bytes=(\d+)-(\d*)", rng)
                if m:
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else end
                    end = min(end, len(self.payload) - 1)
                    status = 206
            body = self.payload[start:end + 1]
            self.send_response(status)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class RefreshTests(unittest.TestCase):
    def test_token_and_discovery(self):
        url = "https://cdn.test/remote_control.php?file=x&acctoken=" + TOKEN
        self.assertEqual(decode_token(url), HASH)
        self.assertEqual(fingerprint(url), HASH)
        html = """
        video_url: 'https://cdn.test/a.mp4/?acctoken=AAA',
        video_alt_url: 'https://cdn.test/b.mp4/?acctoken=BBB',
        <a href="https://cdn.test/c.mp4">x</a>
        """
        links = discover_links(html, "https://site.test/page")
        self.assertEqual(len(links), 3)
        self.assertEqual(links[0]["source"], "video_url")
        ranked = rank_links(links, fingerprint("https://x/?acctoken=" + TOKEN))
        self.assertEqual(len(ranked), 3)

    def test_end_to_end_auto_refresh(self):
        tmp = tempfile.mkdtemp(prefix="mydm-refresh-")
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        httpd.file_url = base + "/file?acctoken=" + TOKEN
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            engine = DownloadEngine(os.path.join(tmp, "dl"), threads=2,
                                    max_concurrent=1,
                                    state_path=os.path.join(tmp, "state.sqlite3"))
            expired = base + "/expired?acctoken=" + TOKEN
            task = engine.add(expired, filename="refreshed.bin",
                              source_url=base + "/page")
            deadline = time.time() + 20
            while task.status not in ("completed", "error", "canceled") and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(task.status, "completed", f"{task.error_code}: {task.error}")
            self.assertEqual(task.url, httpd.file_url)
            with open(task.final_path, "rb") as fh:
                self.assertEqual(fh.read(), Handler.payload)
            engine.shutdown()
        finally:
            httpd.shutdown()
            httpd.server_close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
```

### `tests/test_media_e2e.py`

```python
"""End-to-end HLS download: master playlist -> media playlist -> segments."""

import functools
import http.server
import os
import shutil
import tempfile
import threading
import time
import unittest

from core import DownloadEngine


class MediaE2ETests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mydm-hls-")
        self.web = os.path.join(self.tmp, "web")
        os.makedirs(self.web, exist_ok=True)
        self.payloads = [b"SEGMENT-ZERO", b"SEGMENT-ONE", b"SEGMENT-TWO"]
        with open(os.path.join(self.web, "master.m3u8"), "w") as fh:
            fh.write("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\nlow.m3u8\n")
        with open(os.path.join(self.web, "low.m3u8"), "w") as fh:
            fh.write("#EXTM3U\n#EXTINF:10,\nseg0.ts\n#EXTINF:10,\nseg1.ts\n"
                     "#EXTINF:10,\nseg2.ts\n")
        for i, data in enumerate(self.payloads):
            with open(os.path.join(self.web, f"seg{i}.ts"), "wb") as fh:
                fh.write(data)
        handler = functools.partial(http.server.SimpleHTTPRequestHandler,
                                    directory=self.web)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.state = os.path.join(self.tmp, "state.sqlite3")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_hls_download(self):
        engine = DownloadEngine(os.path.join(self.tmp, "downloads"),
                                threads=3, max_concurrent=1, state_path=self.state)
        task = engine.add(f"http://127.0.0.1:{self.port}/master.m3u8", media=True)
        deadline = time.time() + 15
        while task.status not in ("completed", "error", "canceled") and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(task.status, "completed", task.error)
        with open(task.final_path, "rb") as fh:
            self.assertEqual(fh.read(), b"".join(self.payloads))
        self.assertEqual(task.category, "Video")
        engine.shutdown()


if __name__ == "__main__":
    unittest.main()
```

### `tests/test_native_host.py`

```python
"""Exercise the native messaging host protocol over stdin/stdout."""

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.request

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from app.ipc import IPCServer
from core import DownloadEngine
from tiny_http_server import TinyServer


def call_host(message: dict) -> dict:
    host = os.path.join(PROJECT, "native_host", "host.py")
    data = json.dumps(message).encode("utf-8")
    frame = struct.pack("<I", len(data)) + data
    proc = subprocess.run(
        [sys.executable, host], input=frame, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=15,
    )
    raw = proc.stdout
    if len(raw) < 4:
        raise AssertionError(f"no host response: {proc.stderr.decode(errors='ignore')}")
    (length,) = struct.unpack("<I", raw[:4])
    return json.loads(raw[4:4 + length].decode("utf-8"))


class NativeHostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mydm-host-test-")
        self.engine = DownloadEngine(
            self.tmp, threads=2, max_concurrent=1,
            state_path=os.path.join(self.tmp, "state.sqlite3"),
        )
        self.ipc = IPCServer(self.engine, port=20260)
        self.assertTrue(self.ipc.start(), "could not bind test IPC port")

    def tearDown(self):
        self.ipc.stop()
        self.engine.shutdown()

    def test_ping_and_status(self):
        response = call_host({"id": 7, "action": "ping"})
        self.assertTrue(response["ok"])
        self.assertEqual(response["id"], 7)
        status = call_host({"id": 8, "action": "status"})
        self.assertTrue(status["ok"])
        self.assertIn("tasks", status)

    def test_file_info_callback(self):
        received = []
        ipc = IPCServer(self.engine, port=20261,
                        on_file_info=lambda data: received.append(data))
        self.assertTrue(ipc.start())
        try:
            request = urllib.request.Request(
                "http://127.0.0.1:20261/file-info",
                data=json.dumps({"url": "https://example.test/a.mp4",
                                 "filename": "a.mp4", "title": "A"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            response = json.loads(urllib.request.urlopen(request, timeout=5).read())
            self.assertTrue(response["ok"])
            self.assertEqual(received[0]["filename"], "a.mp4")
        finally:
            ipc.stop()

    def test_enqueue(self):
        with TinyServer() as server:
            response = call_host({
                "id": 9, "action": "enqueue", "url": server.url,
                "filename": "host-test.bin",
            })
            self.assertTrue(response["ok"], response)
            self.assertTrue(response["taskId"])


if __name__ == "__main__":
    unittest.main()
```

### `tests/tiny_http_server.py`

```python
"""Tiny local HTTP server with byte-range support, for engine tests."""

import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAYLOAD = (b"MyDM range-test payload :: " * 32768)  # ~1.2 MB


class RangeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    delay = 0.0  # seconds per 4 KB write; set by TinyServer for slow tests

    def log_message(self, *_args):
        pass

    def _head(self, include_body=True):
        size = len(PAYLOAD)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            match = re.match(r"bytes=(\d+)-(\d*)", rng)
            if match:
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else size - 1
                end = min(end, size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
        body = PAYLOAD[start:end + 1]
        self.send_response(status)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="sample.bin"')
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if include_body:
            try:
                if self.delay:
                    for offset in range(0, len(body), 4096):
                        self.wfile.write(body[offset:offset + 4096])
                        self.wfile.flush()
                        time.sleep(self.delay)
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

    def do_HEAD(self):
        self._head(include_body=False)

    def do_GET(self):
        self._head(include_body=True)


class TinyServer:
    def __init__(self, delay=0.0):
        RangeHandler.delay = delay
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/sample.bin"
```

### `tools/live_check.py`

```python
"""Live start+pause check for the CDN test link (never downloads the whole file).

Usage:
    python tools/live_check.py
    python tools/live_check.py "https://.../remote_control.php?..."

The bundled token expires, so pass a fresh URL (or set PYDM_TEST_URL) when it
does.  Override the expected name with PYDM_TEST_NAME.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import DownloadEngine

DEFAULT_URL = (
    "https://vcdn.porndd.com/remote_control.php?file="
    "LWkC6x27vEPUSqsr5avVD8YvkdWJ3iNmtrdGCgOHTQvD0TCsyrLUo8pKCJ4_Fe4m-"
    "Rqnsirx3ktrJxHJ3QgDae9n2Cdu4SNnYge6fr6gNzOspQDCNOvxqSXsVSzTGre_"
    "Zjk9STkAWoX9-o-rIieb8xmTm6gGF-pW5wjPy9BtCRFzUpHZPUyQVEPTJXXmDBOpR"
    "nl-JJXv1Md-CnJ_.mp4&acctoken="
    "ZGZjOTA3NzAzODkyNzliYjk5ZmY1YjRiNjBjOTc3ZTNhOWNlMTk5MzU5ZGMwMThj"
    "MTQ5OTBmZjY3YTUwOTQ3NHwxNzk1MDY2MTgxfDIzOTI1MHxwb3JuZGQuY29tfDF8"
    "fDM1OTc2OTFlYTFmMmI4NmVmMzVkOTkyNmRiZWZlNWFh"
)
DEFAULT_NAME = "Emma Choice - Detention JOI Fuck Creampie.mp4"
PROBE_BYTES = 3 * 1024 * 1024


def main() -> int:
    url = (sys.argv[1] if len(sys.argv) > 1 else
           os.environ.get("PYDM_TEST_URL", DEFAULT_URL))
    name = os.environ.get("PYDM_TEST_NAME", DEFAULT_NAME)
    tmp = tempfile.mkdtemp(prefix="mydm-live-")
    engine = DownloadEngine(os.path.join(tmp, "dl"), threads=4, max_concurrent=1,
                            state_path=os.path.join(tmp, "state.sqlite3"))
    task = engine.add(url, filename=name, threads=4)
    passed = False
    try:
        deadline = time.time() + 40
        while time.time() < deadline:
            if task.status == "error":
                print(f"FAILED: {task.error_code}: {task.error}")
                break
            if task.status == "downloading" and task.downloaded >= PROBE_BYTES:
                passed = True
                break
            time.sleep(0.1)
        if not passed:
            return 1

        print("STARTED  filename :", task.filename)
        print("         referer  :", task.headers.get("Referer"))
        print("         size     :", task.total_size, "ranges:", task.support_range)
        print("         fetched  :", task.downloaded, "bytes")

        task.pause()
        time.sleep(0.6)
        settled = task.downloaded
        time.sleep(1.0)
        stable = task.downloaded == settled
        print("PAUSED   status   :", task.status)
        print("         bytes    :", settled, "->", task.downloaded, "stable:", stable)
        passed = stable and task.status == "paused"
    finally:
        task.cancel()
        time.sleep(0.5)
        engine.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

### `tools/refresh_check.py`

```python
"""Live expired-link refresh check: re-resolve from the capture page, then
fetch only 3 MiB, pause and cancel. Never downloads the whole file."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import DownloadEngine

EXPIRED_URL = (
    "https://vcdn.porndd.com/remote_control.php?file="
    "lJnLXOgzcoqsxmvYGb4Xy90x_7cS6M7xTChOUR-KTfBZUB6vFBhpsD8tyqyiHp9"
    "I8cYiDuywtFEVRaomjc62xJ4CbFsjZfpk2xeVWdb3sXN2KPb1J3kWqUOXFIyxLZ5"
    "X8rkIG0kcCLkCNwpnamtGCETTPOxBR6vaaYM19TknpBweioSh78QZR56n-oA4"
    "PloIS0WMckwHv2EVe63W.mp4&acctoken="
    "MTU2MmM2NGQ3NjgzY2RlNDVlMTg0ZDM3NzAxNzU4YTNjMDExOTRmMzIyYjFkMWU2NGIwZDk0MWZkN2ZiYjI4NHwxNzk1MDU1OTk0fDE0NTUwMHxwb3JuZGQuY29tfDF8fGRkMDU5MmQ1ZDYwZDY2MDM3MDgwMWVhOWRkYjQ5ZGQw"
)
SOURCE_URL = (
    "https://porndd.com/video/11535/claudy-asmr-14-nov-2026-massage-you-need-"
    "this-olympian-tier/"
)


def main() -> int:
    url = os.environ.get("PYDM_EXPIRED_URL", EXPIRED_URL)
    source = os.environ.get("PYDM_SOURCE_URL", SOURCE_URL)
    tmp = tempfile.mkdtemp(prefix="mydm-refresh-")
    engine = DownloadEngine(os.path.join(tmp, "dl"), threads=4, max_concurrent=1,
                            state_path=os.path.join(tmp, "state.sqlite3"))
    task = engine.add(url, filename="claudy-asmr-refresh.mp4", source_url=source,
                      threads=4)
    passed = False
    try:
        deadline = time.time() + 60
        refreshed = False
        while time.time() < deadline:
            if task.url != url and not refreshed:
                refreshed = True
                print("REFRESHED new url:", task.url[:160])
            if task.status == "error":
                print("FAILED:", task.error_code, task.error)
                break
            if refreshed and task.status == "downloading" and \
                    task.downloaded >= 3 * 1024 * 1024:
                passed = True
                break
            time.sleep(0.1)
        if not passed:
            return 1
        print("STARTED  filename:", task.filename)
        print("         size    :", task.total_size, "ranges:", task.support_range)
        print("         fetched :", task.downloaded)
        task.pause()
        time.sleep(0.6)
        settled = task.downloaded
        time.sleep(1.0)
        stable = settled == task.downloaded
        print("PAUSED   status:", task.status, "stable:", stable)
        passed = stable and task.status == "paused"
    finally:
        task.cancel()
        time.sleep(0.5)
        engine.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

---

End of document.
