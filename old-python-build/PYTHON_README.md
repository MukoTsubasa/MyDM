# MyDM

> **Status update (18 December 2026):** This README describes the legacy
> Python application and its Python browser extension (including its HTTP
> fallback). For the current packaged native Edge/Chromium extension
> (`com.mydm.host`, native-only packaged worker, durable-ack rules),
> [`../native/BROWSER_EXTENSION.md`](../native/BROWSER_EXTENSION.md) is
> authoritative; do not read the legacy fallback below as describing the
> packaged build. Nothing here clears the parity gate or claims a native
> rebuild.

An experimental **C++/Win32 native preview** lives in [`native/`](native/README.md).
It has separate state and is not yet a replacement for the installed Python
1.0.2 Beta release; see its feature and safety limitations before testing it.

An IDM-style download manager built in **Python 3.14** with Chromium and Firefox
browser extensions. The download engine and persistence use only the standard
library; the UI additionally uses **Pillow** for anti-aliased toolbar icons
(`python -m pip install Pillow`) and **tkinterdnd2** for native Windows
file drag-out (`python -m pip install tkinterdnd2`). It follows the architecture in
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
- **Queues & scheduler** — named queues with simultaneous-file limits, per-queue
  one-time or weekday windows, ordered Files tab with drag-to-reorder, and
  global/per-job token-bucket speed limits. New queues start **stopped** until
  started explicitly. Completed downloads leave their queue (the file and its
  chunks stay); failed downloads are labeled Error and sink to the bottom.
- **Categories** — ordered rules route finished files into Video/Music/
  Archives/Programs/Documents/Images folders.
- **Validators & edge cases** — ETag/Last-Modified change detection, `200 OK`
  on a Range request fallback, `416` handling, disk-space pre-check, signed URL
  refresh without losing segments, checksum verification (§4.5). Servers
  without ranges or Content-Length use a full sequential stream rather than
  treating a partial response as a completed file; these streams restart from
  byte zero if interrupted because the server cannot resume by range.
  Pause promptly interrupts active reads and low speed limits remain usable.
- **Browser integration** — MV3 Chromium extension and Firefox WebExtension
  capture downloads. Automatic takeover requires a matching successful GET
  observed by the extension; the browser keeps the download if the app is
  offline or rejects it. Manual links, an opt-in bulk link picker
  (`Alt+Shift+D`) and a bounded HLS playlist bridge are supported. The native
  messaging host and HTTP fallback share one validated capture DTO and an
  idempotent capture ID, so a retry cannot create a duplicate download.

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
└─ tests/                       # engine, GUI, persistence and HLS regressions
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

## Self-contained beta builds and updates

The installed beta does **not** require Python on the target machine. Python is
needed only on the build machine.

```bat
python tools\build_release.py --version 1.0.2 --set-version --notes "What changed"
```

That command runs the tests, builds `MyDM.exe`, `MyDMHost.exe`,
`MyDMUpdater.exe` and `MyDMUninstall.exe`, then writes this local feed:

```text
%LOCALAPPDATA%\MyDM\releases\
  latest.json
  MyDM-1.0.2.zip
  tools\MyDMUpdater.exe
  tools\MyDMUninstall.exe
  tools\MyDMHost.exe
```

Build a single-file installer for the latest release:

```bat
python tools\build_installer.py
```

That creates `MyDM-Setup-<version>.exe` in the project root. Run it as
**administrator**; it suggests `C:\Program Files\MyDM` and creates that folder,
but you may choose any destination. The installer shows a per-file progress bar,
offers Desktop and Start Menu shortcuts, and has a Finish button; ticking
**Open MyDM after install** launches the app when Finish is clicked. The installer
is fully self-contained and needs no Python. For unattended installs from an
elevated shell:

```bat
MyDM-Setup-1.0.1.exe --install-dir "D:\Apps\MyDM" --no-launch
```

The installer identifies existing builds by `mydm-install.json` in their
installation folder and the Windows Apps/Uninstall registration. It preselects
the registered folder; a newer package offers **Update** while a same-version
package requires explicitly selecting **Overwrite / repair**. Unattended
installations use `--replace` for the latter. Options also include
`--no-shortcut`, `--no-start-menu`, `--no-host`, `--startup`, and `--extension-id`.

Settings and downloads remain in `%APPDATA%\MyDM`; the updater is always placed
in the selected install folder as `MyDMUpdater.exe`. Before applying an update,
MyDM stages a copy in `%LOCALAPPDATA%\MyDM\updater`, outside the folder being
replaced; this prevents the running updater from locking its own install folder. In the
installed app, choose **Help → Check for updates…** to apply a newer release.
MyDM pauses downloads, saves state, closes, and the detached updater swaps to
the verified new build and restarts it. If the new build does not start, the
previous build is restored automatically.

The native host is registered as the self-contained `MyDMHost.exe` by the
installer. **Uninstall MyDM** is available in Windows Apps & Features and the
Start Menu. The uninstaller defaults to **Keep settings and download history**;
uncheck it for a full uninstall of MyDM settings and database. Downloaded files
and build/release packages are not deleted. The uninstaller executable lives at
`%LOCALAPPDATA%\MyDM\uninstaller\MyDMUninstall.exe`, outside the folder it
removes. `installer\uninstall.ps1` is an optional wrapper around that executable.

Closing MyDM with the title-bar X hides it in the Windows notification area.
Right-click its tray icon for **Restore** and **Exit**; Exit closes downloads
cleanly. Updates also exit cleanly after staging their replacement.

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
  Scheduler, Start Qu..., Stop Qu..., Grabber, Tell a Friend. The arrows beside
  Start/Stop Queue select a queue directly.
- **Left sidebar:** All Downloads / Compressed / Documents / Music / Programs /
  Video, plus Unfinished, Finished, Grabber projects and named queue children
  (click a queue to show its members). Queue rows show a compact member count
  and Running/Stopped state; the Scheduler shows the queue limit and schedule.
- **Task list columns:** File Name, Size, Status, Time left, Transfer rate,
  Last Try Date and Description appear in one horizontally scrolling list.
  File icons and names share the first File Name column; Queue is shown in the
  sidebar and Scheduler, not the file list. Description stays last and fills
  the remaining space; its outer right edge cannot be dragged wider. Thin
  separators distinguish rows.
  Right-click a row for Resume / Stop / Cancel /
  Refresh link / Open file / Open folder / Delete. **View → Details** toggles a
  per-segment progress panel.

## IDM menus and Options coverage

**Security note:** The browser IPC service binds to `127.0.0.1` and rejects
unexpected `Host` and `Origin` values, but local callers are not authenticated.
Do not forward/expose its port. Public `/config` and `/status` responses omit
saved credentials, private paths, and signed download URLs.

- **Tasks:** Add new download, batch download (list or `#`/`{#}` pattern), batch
  from clipboard, site grabber (saved projects with bounded one- or multi-page
  scans, filters, result selection and categories), show drop target,
  export/import (text or MyDM JSON), and Exit.
- **File:** Download Now, Stop/Pause, Remove, Redownload, Open file/folder and
  Properties, enabled according to the selected download's state.
- **Downloads:** Pause All, Stop All, Delete All Completed, Find/Find Next
  (`Ctrl-F`/`F3`), queue Scheduler (per-queue one-time or weekday windows,
  optional independent stop time, startup option, periodic synchronization
  with recheck interval, bounded retries, ordered Files tab and
  simultaneous-file limit), per-queue
  Start/Stop, Speed Limiter On/Off, and Options. Files can be dragged to a new
  position in the Scheduler (errors stay at the bottom), and closing the
  Scheduler never stops a running queue. Deleting a queue moves its members to
  Main or leaves them paused and unassigned; it never removes downloads,
  chunks, or files. Scheduler Start/Stop buttons are disabled when their action
  does not apply; queue-selection arrows appear only on the main toolbar.
  The Files tab uses arrow and X buttons for ordering and removal. Apply is
  available only when the simultaneous-file limit changes; Close saves pending
  changes automatically without a confirmation prompt.
- **View:** Hide/show categories, sorting by addition, name, size, status,
  time left, rate, last attempt, description, queue, path, referer or source
  page; ascending/descending header sort; independent toolbar customization;
  column visibility/order/width, details panel, font and English-only language.
  **View → Light mode** switches between the dark and white palettes and saves
  the choice. Older pinned-width preferences load into the common column widths.
  Geometry and UI
  settings persist atomically in `%APPDATA%\MyDM\config.json`; queue definitions
  and membership persist in SQLite.
- **Options:** General (Windows startup; clipboard capture and force/bypass keys
  are displayed disabled because they are not wired up), File
  Types (extensions and site/URL exclusions enforced on browser capture),
  Connection (default and per-host threads, global speed), Save To (base and
  chunk folders, category folders, remembered folder, server file dates),
  Downloads (dialog visibility, queue panel, resume validator, manual user
  agent), HTTP Proxy (HTTP(S) proxy and bypass patterns; SOCKS is unsupported), Site Logins (DPAPI
  protected Basic-auth credentials), and Sounds (optional completion/error
  WAV files). Dial-Up/VPN, timed quota windows, antivirus hooks, multi-page
  crawling, toolbar drag-and-drop editing and localization are intentionally
  not implemented; MyDM has no licensing/registration requirement.

## XDM-inspired behaviour

- Completed jobs retain their status, progress, and actual output path after
  restart; older databases are migrated without losing segment-to-chunk
  identities. The progress view uses fixed connection slots and absolute
  byte offsets. Completion notices are emitted only for newly finished jobs,
  not for every historical download on launch.
- The GUI refresh timer survives rendering exceptions, avoids reattaching
  unchanged rows, and clears stale speed/ETA on completion.
- Windows uses per-monitor DPI awareness to avoid blurry bitmap scaling; the
  dark title bar and menu strip match the main window. The full reference
  toolbar is retained with 4x-supersampled Pillow-rendered icons (LANCZOS
  downscaled to the DPI-aware size) and readable columns. Category and Windows
  shell icons snap to 16/20/24-pixel icon metrics.
  The Description column is blank unless a description is explicitly entered;
  double-clicking a download opens File Properties with the source-page link,
  address, save path, referer, and editable description. Completion actions
  open the captured output path, report launch errors, and keep the notice
  open when an action fails.
- Browser-captured Download File Info is brought above other windows while it
  awaits a choice. The main list uses IDM-matched Tahoma 8pt typography,
  ~21-pixel rows at 125% DPI, and a compact window sized from the live IDM
  reference; controls and file icons follow monitor DPI. File Properties
  opens centered over the main window. Files already saved in their category
  folder are not renamed with a spurious " (1)" suffix.
- New downloads default to the matching category subfolder under
  `C:\Users\Muko\Downloads` (or the user's Downloads directory); General
  downloads remain in Downloads. Column headings can be dragged to widen
  File Name, Size, and other columns, with horizontal scrolling instead of
  hiding them. Chunk files are written to `E:\MyDM temp` by default on Windows;
  the destination and chunk folder are configurable separately in Options.
  Paused jobs retain their original chunk directory so they can resume safely.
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
- HLS/DASH refuses DRM-protected manifests cleanly; optional AES-128
  key/IV overrides via `MYDM_HLS_KEY` / `MYDM_HLS_IV` require pycryptodome, and
  `MYDM_SKIP_UNAVAILABLE=1` to continue past dead fragments.

## Storage, chunk files & recovery

Downloads follow IDM's on-disk model:

- Each connection writes to its **own chunk file** under the configured chunk
  folder (`E:\MyDM temp\<task id>\seg_00000.part` by default on Windows).
  Paused jobs keep their original chunk folder so a settings change cannot
  break resuming.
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

Tests cover segmented download integrity, pause/resume, persistence across app restarts, chunk files & merge,
dynamic splitting, filename resolution, rate limiting, category routing,
HLS/DASH parsing, a full HLS end-to-end download, and the native-host protocol.

## Remaining gaps vs IDM

- Site grabber / recursive spider, multi-language UI, tray icon and themes.
- Proxy / NTLM/Kerberos authentication UI (header/cookie forwarding works).
- Per-queue byte quotas and power actions after queue completion.
- Periodic synchronization (comparing validators and replacing changed files)
  is not offered; scheduled queues download pending items but do not refresh
  previously completed files. Retry limits are not offered until queue-level
  backoff is implemented and tested.
- AES-128 HLS needs `pycryptodome` installed; ffmpeg must be on PATH for remux.
- The loopback IPC rejects unexpected `Host`/`Origin` headers, caps request
  bodies and blocks private-network probe/proxy targets, but it is not a
  substitute for an OS firewall. Only the installed extension's origin and the
  native messaging host may mutate downloads.
- The HLS playlist bridge is opt-in, default-off, and only works in Chromium
  builds that allow MAIN-world content scripts; other players fall back to a
  normal manifest fetch. The bulk picker cannot read cross-origin iframes and
  never reloads a page without an explicit confirmation.
- Firefox native messaging needs the real `moz-extension://` origin from
  `about:debugging` passed to `install.py`; otherwise HTTP IPC is used.
- Repeated root directories are stored in SQLite, not yet a separate "downloads
  database" import/export UI.
