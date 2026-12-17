# MyDM

A download manager for Windows. The **current build is native C++/Win32**
(`native/`); the earlier Python 1.0.2 Beta implementation is kept for reference
in [`old-python-build/`](old-python-build/).

## Current build (C++/Win32)

A single self-contained executable that uses only Windows libraries - no
Python runtime is required. It shares no process, window, mutex or database
with the installed Python Beta.

### Features

- **Downloads** - HTTP/HTTPS single-stream and multi-segment transfers,
  redirect handling, per-segment checkpoints, pause/resume across restarts,
  and safe restart when the server content changed.
- **Resume safety** - a saved partial is reused only when the total size
  is known, the checkpoint equals the file length and the validator is
  trustworthy; otherwise old bytes are kept until the server returns a full
  response. Segment resets are committed to the database before the file is
  touched, and a failed reset keeps the file and cursors.
- **Queues and scheduling** - named queues with independent active limits
  and running states, Start/Stop Queue split buttons with separate pickers,
  retry limits with backoff, per-queue schedules, and per-host connection
  limits.
- **Browser capture** - opt-in native messaging host (`com.mydm.preview.host`
  for the preview) with capture deduplication by capture ID, allowlisted
  header replay, cookies and referer; the capture prompt and File Info flow.
- **Media** - HLS and DASH downloads (playlists, init segments, byte ranges,
  AES-128 keys) merged to `.ts`/`.mp4`, with an optional ffmpeg remux.
- **Grabber and link preview** - page scanning with project persistence, and
  link resolution with size/type detection.
- **Network policy** - every resolved address is validated and the transfer
  dials the validated address while keeping the original Host/SNI and TLS
  identity. Captured and unknown-origin jobs are public-only; explicitly
  manual jobs may use LAN addresses. Named proxies are accepted only for
  manual jobs; unsupported or ambiguous routes fail closed.
- **Python profile migration** - `--migrate-python-config` imports config and
  download history transactionally and idempotently. It never writes the
  Python database, never treats Python bytes as a native checkpoint, and
  imported jobs resume in their own work files.
- **Updater** - update feed handling, staged package download with SHA-256
  verification, backups, and a detached updater. Package signing is not yet
  required.
- **UI** - Python-matching main window, menus, toolbar, sidebar, seven-column
  download list, Options/Site Logins/Scheduler/Queues dialogs, dark and light
  themes, and per-monitor DPI awareness.

### Build and test

```powershell
# from the repository root
powershell -File native\build.ps1
```

The build produces `native\out\MyDMNative.exe` and runs a SQLite persistence
smoke test. To run the native test suite against a separate preview build:

```powershell
$env:MYDM_NATIVE_TEST_EXE = "C:\path\to\MyDMNative.exe"
python -m unittest discover -s tests -t . -v
```

See [`native/README.md`](native/README.md) for details, and
`python native\parity_gate.py` for the replacement-readiness inventory
(currently `BLOCKED` on `download_dns_pinning` and `ui_parity`).

## Repository layout

| Path | Contents |
|---|---|
| `native/` | Current C++/Win32 build, headers, build script and docs |
| `tests/` | Native test suite (some tests use the Python reference for parity) |
| `extension/`, `firefox_extension/` | Browser extensions (Chromium and Firefox) |
| `old-python-build/` | Legacy Python implementation, specs, tools, installer scripts and its own tests |

## Status

The native build is not yet a replacement for the installed Beta. The
replacement gate is still blocked on the remaining DNS-pinning runtime matrix
(pinned proxy CONNECT, installed-switch proof) and UI parity sign-off. Do not
point it at the installed application's data until the switch is verified and
authorized.
