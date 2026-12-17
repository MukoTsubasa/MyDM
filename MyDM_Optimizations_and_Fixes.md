# MyDM: Optimizations, Fixes & Fine-Tuning

Based on `MyDM_Complete_Guide_1.md` (the current project state). Companion files:

| File | What it is |
| :--- | :--- |
| `mydm_runtime_pause_fixes.patch` | Unified diff against the source embedded in the guide (7 files, includes new tests). Dry-run verified to apply cleanly |
| `mydm_bench.zip` | The benchmark scripts used for every number below (stdlib only) |

---

## 1. How this was done, and the headline

I extracted the source from the guide, ran **your actual engine** against a local, throttled, range-capable HTTP server, measured pause/resume behavior, found the causes, patched them, and re-measured. Everything in section 2 is a measured result unless marked "from code reading".

The pause lag is real and has **three causes**, not one. Fixing only the visible one would have left the other two.

### Measured before / after

Eight connections, per-connection speed throttled on the server. "Caller" is the thread that called `task.pause()`, which in your GUI is the **Tk main thread**.

| Metric | Current | Patched |
| :--- | :--- | :--- |
| `pause()` blocks the caller, 300 kB/s per connection | **195 ms** | **1 ms** |
| `pause()` blocks the caller, 3 MB/s per connection | 28 ms | 3 ms |
| Data still arriving on disk after pause, 300 kB/s | 195 ms | 1 ms |
| First data after `resume()`, 300 kB/s | 473 ms | 5 ms |
| Pause during the probe phase | Silently **reverts to "downloading"** when the probe ends (probe took 16.7 s at 200 kB/s) | Stays paused; the probe-phase test finishes in ~2 s (was 16.7 s) |
| Speed limit below 128 KiB/s (e.g. 100 kB/s) | **Download freezes forever** | Works |
| Link expires (403) while paused, then resume | Never ends: status stays "downloading", **58 segments** after 30 s | `NEEDS_REFRESH` after 4 s, 4 segments |
| Split + app restart, then finish | Error: `final size mismatch` | Completes, **byte-identical** |
| Loopback throughput (384 MiB, 8 threads) | 128-271 MB/s | 168-233 MB/s, slightly lower CPU (see 5.3) |

The existing 25 tests pass after the patch (two were updated for intentional behavior changes, see 6.3), plus 6 new regression tests (31 total, all green). On your current code every new behavior test fails or hangs.

---

## 2. Findings, ranked

Severity: **S1** corrupts data or hangs the job · **S2** user-visible bug or lag · **S3** performance/hygiene.

| ID | Sev | Area | Finding |
| :--- | :--- | :--- | :--- |
| F1 | S2 | Pause | `pause()` closes live responses on the calling (GUI) thread. `HTTPResponse.close()` takes the `BufferedReader` lock, which the reading worker holds for its whole blocking read, so the GUI thread waits for the slowest connection. Also true over HTTPS |
| F2 | S2 | Pause | Workers block in `response.read(128 KiB)`, which waits for the **full** 128 KiB. Pause is noticed only after that fills (0.4 s at 300 kB/s, 13 s at 10 kB/s) |
| F3 | S2 | Pause | The rate limiter's `acquire()` loop never checks pause/cancel. A throttled worker stays inside it until tokens arrive |
| F4 | S2 | Pause | `pause()` runs SQLite writes (`get_job` + `update_job` + segment rewrite) on the GUI thread, behind the store lock that workers also hold |
| F5 | S2 | Pause | Pausing while `prepare()` runs is overwritten: `run()` sets `status = "downloading"` afterwards, while workers stay gated. UI says downloading, speed is 0 |
| F6 | S1 | Limiter | Bucket capacity equals the rate, so any limit below 128 KiB/s can never satisfy a 128 KiB acquire. The worker spins forever |
| F7 | S1 | Resume | Chunk files are named `seg_<index>`, but on restore indexes are renumbered **by byte order**. After any split, segments read each other's files after a restart |
| F8 | S1 | Resume | Restore **drops completed segments** (`if current > end: continue`), so their chunk files are never merged: `final size mismatch` after any restart where a segment had finished |
| F9 | S1 | Failure handling | A segment that exhausts its retries is re-queued forever, and failed segments stay "active", so they keep being **split**. A 403/410 never ends the job: segments grew to 58 in 30 s, `NEEDS_REFRESH`/link-refresh never triggers, and the GUI polls an ever-growing segment list |
| F10 | S2 | Startup | Probe reads **3 MiB** synchronously before any worker starts and is not interruptible. On a slow origin that is tens of seconds of "downloading" with nothing happening |
| F11 | S2 | Media | HLS/DASH downloads ignore pause and cancel entirely (no checks in the worker pool). The Pause button changes the label only |
| F12 | S2 | GUI | "Stop All" calls `cancel()`, which **deletes** chunks and the DB row. Stop should keep resumability |
| F13 | S2 | GUI | Every 300 ms refresh builds a dict for every task **including every segment**. With hundreds of segments (F9, or the 256 KiB split floor) this is the main UI cost |
| F14 | S2 | Correctness | A 200 reply to a request carrying `If-Range` is treated as "server ignores ranges" and silently drops the whole job to single-stream. CDN edges with per-edge ETags can trigger this. The probe also sends `If-Range` on resume, so a changed file becomes single-stream |
| F15 | S2 | Correctness | A short body (server closes early) marks the segment `done`; the merge later fails with "short by N bytes" instead of retrying |
| F16 | S2 | Correctness | `downloaded` is a per-run counter that resets to 0 on every resume, skewing ETA and the persisted `bytes_downloaded` |
| F17 | S3 | Splitting | Only the worker that just *finished* may split, once, and only after a 3 s guard. Other idle workers never steal. Splits ignore protocol limits (`support_range` unchecked) and there is no segment cap |
| F18 | S3 | Splitting | `MIN_SPLIT_BYTES = 256 KiB` yields many tiny chunk files (NTFS metadata + antivirus scanning each handle) and connection churn |
| F19 | S3 | Startup | `thread_count` segments are created regardless of file size (a 3 MB file opens 8 connections) |
| F20 | S3 | CPU | A new `ssl` context per HTTPS connection reloads the CA store (tens of ms on Windows) for every probe, segment and retry |
| F21 | S3 | CPU/DB | `_persist_job` runs `SELECT` + `UPDATE` every 0.5 s per task; `random.randint` per chunk (no benefit) |
| F22 | S3 | Merge | Final merge copies the whole file again with small reads; single-connection downloads are copied needlessly |
| F23 | S3 | Retries | 3 attempts per segment, counter never reset on progress: a flaky but progressing connection fails the job |

Found by code reading only, **not patched** (see section 7): unknown-size (chunked) downloads fail, HLS picks `variants[0]`, HLS default IV derived from the filename.

---

## 3. Why pause lags: the mechanism

```text
GUI thread                         worker thread (x8)                    network
---------                          ------------------                    -------
pause() -> sets flags
        -> persist job (SQLite)  <- waits for store lock held by a worker's segment rewrite   [F4]
        -> response.close()      <- needs BufferedReader lock ---------+
                                      holds that lock inside           |
                                      response.read(131072) -----------+--> waits until 128 KiB
                                      (blocks until the FULL chunk)          arrived              [F1, F2]
        -> (UI frozen for the sum of these waits)
                                   rate_limiter.acquire() keeps looping
                                   until tokens exist, ignoring pause                             [F3]
```

Measured on TLS as well: `resp.close()` from another thread blocked **1.76 s** with a 50 kB/s connection, and without end on a stalled connection. Shutting the socket down from the other thread unblocked the reader in **0.1 ms**.

Latency budget before: `max over connections of (time to fill 128 KiB)` + store-lock wait + limiter wait. After: one `recv()`.

---

## 4. The fixes

The patch applies all of these. The code below is the core of each; the patch has the complete versions.

### 4.1 Pause path (F1-F5)

**Wake blocked readers at socket level, never via `close()`:**

```python
def _abort_response(response):
    try:
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)   # no BufferedReader lock involved
    except Exception:
        pass
```

`response.fp.raw._sock` is a CPython implementation detail (`HTTPResponse.fp` is a `BufferedReader` over `SocketIO`). It held on Python 3.12 for HTTP and HTTPS. The `except` makes a future change degrade to "slower pause", not a crash. If you later switch to `http.client` connections directly, use `conn.sock.shutdown(...)` instead (public API).

**Read with `read1()` so the pause flag is checked every few KiB:**

```python
block = response.read1(min(CHUNK, want))     # returns as soon as ANY data is available
```

**Event gate instead of polling.** Workers parked while paused wait on an `Event`, so resume is instant (no 50-100 ms polls):

```python
def _wait_running(self):
    while not self._cancel.is_set():
        if self._running.wait(1.0):
            return not self._cancel.is_set()
    return False
```

**New `pause()`: flip state, shutdown sockets, hand DB work to a thread, return:**

```python
def pause(self):
    ...
    self._enter_halt()          # _paused + _halt set, _running cleared
    self.status = "paused"
    self.speed = 0.0
    self._abort_all()           # socket shutdown, microseconds
    self._persist_async()       # SQLite on a background thread, never the caller's
```

**A pause during `prepare()` survives:**

```python
self.status = "paused" if self._paused.is_set() else "downloading"
```

**The probe now fetches 64 KiB, not 3 MiB** (`PROBE_LEN`). It only needs headers and a sniffable head, and the probe request no longer sends `If-Range`.

### 4.2 Rate limiter (F3, F6): `core/ratelimit.py` rewritten

* Capacity is at least one read chunk (`max(rate, 256 KiB)`, at most 8 MiB), so low limits work.
* Debt-based reservation: take the tokens now, sleep off the deficit. No polling loop.
* The wait is interruptible: `acquire(job_id, amount, stop=event)` returns `False` the moment the event is set. The worker keeps the block it already read and writes it, then pauses: **no data is lost or re-downloaded**.

### 4.3 Resume correctness (F7, F8)

* Chunk files are named by the segment's **start offset**: `seg_0000012582912.part` (still under `.mydm-parts/<job id>/`). A start never changes (only `end` shrinks on a split) and survives restarts.
* Restore keeps completed segments (`status="done"`) so the merge sees every chunk, and a missing chunk file now means `current = start` (no data), not "trust the DB".
* **Upgrade note:** old `seg_<index>.part` files in the temp folder are not recognized. In-progress downloads from the old version restart their segments (their DB rows stay valid). The old 5-digit files (`seg_00000.part`, in `<destination>\.mydm-parts\<job id>\`) are left behind and are removed when that job finishes or is removed; delete them by hand if you abandon the job.

### 4.4 Failure policy (F9, F15, F23)

* Per-request attempts: `MAX_ATTEMPTS = 6`, counter resets whenever bytes arrived.
* Errors are classified once, in `_handle_failure`:
  * `401/407` → `AUTH_REQUIRED`, `403/410` (no healthy peers) → `NEEDS_REFRESH`, other 4xx → `HTTP_FATAL`: **fail fast**, which finally lets your link-refresh logic run.
  * `408/425/429/503`, 5xx, timeouts, resets, short bodies → retry with back-off (`Retry-After` honored, capped at 60 s).
* A failed piece is **re-queued with back-off but never split**. The job fails only when a fail-fast code occurs, or retries are exhausted **and nobody else is active** (one flaky piece must not kill a job whose other connections are healthy).
* A short body now raises `_ShortRead` and retries instead of marking the segment done.
* `run()` reports the segment that actually failed (`status == "error"`), not whichever not-done segment came first, so the right error code reaches the refresh logic.

### 4.5 Splitting and startup (F17-F19)

```python
count = min(self.thread_count, max(1, self.total_size // MIN_INITIAL_SEGMENT))   # 2 MiB per connection
...
per_connection = self._speed_ema / max(1, self._active_count)
min_split = max(MIN_SPLIT_BYTES, int(per_connection))      # ≈ 1 s of data at the current speed
```

* Idle workers now **steal** (they call `_split_largest()` when the queue is empty), instead of only the worker that finished.
* The split threshold adapts: at 5 MB/s per connection it will not split below ~5 MiB (the handshake costs more than it saves); at 300 kB/s the 256 KiB floor applies.
* `MAX_SEGMENTS = 64`, no splitting when `support_range` is false, no splitting while paused or failed, over-read after a split is clamped (previously a block could cross the new `end`).
* Splits no longer write to SQLite on the hot path; the monitor persists `_segments_dirty`.

### 4.6 Other correctness (F14-F16)

* `If-Range` handling: a 200 reply to an `If-Range` request retries once without it; a changed file is still caught by the `Content-Range` total check. The probe never sends `If-Range`.
* `downloaded` = `sum(current - start)` over segments: survives pause/resume/restart, so ETA and `bytes_downloaded` stay right.

### 4.7 Media (F11)

`download_media` workers now call `task._wait_running()` before each segment: pause parks them, cancel aborts, and the workdir is cleaned on cancel. An in-flight HLS segment finishes before the pause takes effect (segments are small).

### 4.8 GUI (F12, F13)

```python
tasks = self.engine.list_tasks(segments=False)      # segments only for open progress dialogs
```

`Stop All` now **pauses** queued/downloading tasks instead of cancelling (and deleting) them. If you really want cancel-all, add a separate "Cancel All" button.

### 4.9 CPU and I/O hygiene (F20-F22)

* One process-wide `ssl.SSLContext` through a shared opener (`_OPENER`).
* `_persist_job` skips the `SELECT` after the first call; the monitor writes the job row every 2 s instead of every 0.5 s.
* Chunk files open with a 64 KiB write buffer (reads ≥ 64 KiB bypass it) and flush at least every 0.5 s so a crash loses little on slow links. The chunk file size stays the source of truth for progress.
* Merge uses 8 MiB `readinto` buffers; a **single-segment** download is renamed instead of copied (zero-copy finalize).
* Removed the per-chunk `random.randint`.

---

## 5. Tuning knobs

All in `core/downloader.py` unless noted.

| Constant | Now | Raise when | Lower when |
| :--- | :--- | :--- | :--- |
| `MIN_INITIAL_SEGMENT` | 2 MiB | Many small files over high-latency links | You want maximum parallelism on mid-size files |
| `MIN_SPLIT_BYTES` | 256 KiB | Antivirus/NTFS overhead from many chunk files shows up | Origins with very slow tails |
| `MAX_SEGMENTS` | 64 | Rarely | Weak machines (fewer rows/files) |
| `MAX_ATTEMPTS` | 6 | Very flaky links | You want faster failure reporting |
| `CHUNK` | 128 KiB | Fast LAN/loopback (256 KiB) | Never needed |
| `WRITE_BUFFER` | 64 KiB | Spinning disks | n/a |
| `READ_TIMEOUT` | 40 s | Slow mobile links | You want stalled connections recycled sooner (20 s) |
| `PERSIST_INTERVAL` | 1 MiB | Many connections on HDD | n/a |
| `ratelimit.MAX_BURST` | 8 MiB | n/a | Strict shaping |

Windows specifics worth doing regardless of code: add the **download temp folder and destination** to Microsoft Defender's exclusion list. Real-time scanning of many chunk files and handles is the biggest hidden cost on Windows. Keep the temp folder on the **same volume** as the destination so the final move stays a rename.

### Throughput check

Loopback, 384 MiB, 8 threads, alternating runs: current 128 / 249 / 271 MB/s, patched 168 / 222 / 233 MB/s. Run-to-run noise on a shared box is larger than the gap, CPU was equal or slightly lower, and the current build used 18-26 segments against 8, which gives it extra parallelism on a link with no per-connection limit. Treat throughput as **unchanged within noise**; the gains are latency, correctness and CPU/DB overhead. Re-measure on your real network.

---

## 6. Applying the patch

### 6.1 Steps

```bash
cd <your MyDM folder>
patch -p1 --dry-run < mydm_runtime_pause_fixes.patch    # verify first
patch -p1 < mydm_runtime_pause_fixes.patch
python -m unittest discover -s tests
```

If your files have Windows (CRLF) line endings and `patch` complains, use `git apply --ignore-whitespace mydm_runtime_pause_fixes.patch` (inside a git repo). The patch touches `app/main.py`, `core/downloader.py`, `core/media.py`, `core/ratelimit.py` and three test files.

### 6.2 Behavior changes you will notice

| Change | Why |
| :--- | :--- |
| Small files use fewer connections | One connection per 2 MiB, up to your thread setting |
| Stop All pauses instead of cancelling | Keeps progress |
| Failed links end as an error in seconds and trigger refresh | Previously hung forever |
| Chunk files renamed (`seg_<start>.part`) | See 4.3 upgrade note |
| `RateLimiter.acquire()` takes an optional `stop` event and returns `bool` | Interruptible waits. Existing calls still work |
| `list_tasks(segments=True)` has a new parameter | Callers that need segments pass `True` (default) |

### 6.3 Test changes

* `test_segmented_download` now asserts `1 <= segments <= 4` (the 2 MiB minimum applies to the small test payload).
* `test_dynamic_midpoint_split` sets `support_range = True` (splitting is correctly refused otherwise).
* New `tests/test_pause_and_resume.py` (6 tests): limiter below chunk size, interruptible wait, prompt pause/resume (< 50 ms), pause-during-probe, restart-after-splits byte equality, expired link fails fast without runaway segments. Run against your **current** code, each of them fails or hangs (the expiry test hangs because that is the bug itself), so they work as regression guards. Run them one at a time with a timeout when checking the old tree.

---

## 7. Not fixed: recommended next steps

Ordered by value. Items 1-3 were observed by running the code; 4-6 are from reading.

1. **Unknown-size (chunked) downloads fail** in both versions: a server with no `Content-Length` ends as `1 segment(s) failed`. Design: when `total_size == 0`, use one segment with a sentinel end, send no `Range`, accept 200, read to EOF, then set `end = current - 1` and `total_size = current` before the merge.
2. **Keep-alive connection reuse.** `urllib` opens a fresh TCP+TLS connection for every segment and retry. A small per-worker `http.client` connection wrapper (public `conn.sock` for the abort, reuse across segments, request the resolved final URL instead of re-following redirects each time, fall back to the original URL on 403/410) removes a round-trip-and-handshake from every segment start. Biggest remaining throughput/latency win, moderate effort.
3. **Merge-as-you-go or sparse single file.** The final merge still rewrites the whole file and needs ~2x disk. Two options: (a) merge the contiguous prefix in the background as segments finish, persisting a `merged_upto` offset; or (b) return to one preallocated sparse file with offset writes (no merge at all), keeping chunk-size-style safety via fsync-then-persist watermarks. (b) is simpler and faster; (a) keeps your current IDM-style layout.
4. **HLS variant choice and IV** *(from code reading)*: the master playlist selection takes `variants[0]` rather than the highest bandwidth, and the default AES-128 IV is derived from digits in the segment filename rather than `#EXT-X-MEDIA-SEQUENCE + index`. Wrong for many streams. DASH `SegmentTimeline` handling deserves a test with a real manifest.
5. **Rate-limit placement.** The limiter delays the *next* read after data has arrived, so TCP buffers allow short bursts above the cap. Acceptable for a desktop tool; to be stricter, shrink `CHUNK` while a limit is active.
6. **`_classify_refusal` is a heuristic** ("peers still reading means busy"). It now only matters for 403; a 403 during a brief gap with no active peers is classified as expired. Keep the link-refresh prompt non-destructive (it is: segments are kept).

---

## 8. Verification and caveats

* **Environment:** Linux, Python 3.12, loopback, one TLS check. Windows/macOS were **not** run. The mechanism (reader-lock blocking, socket shutdown) is not platform-specific, but absolute numbers will differ. Please run `mydm_bench.zip` on your Windows machine (`python pause_bench.py <tree> 300000 8` on current vs patched) to confirm.
* **HTTPS:** `_abort_response` was verified over TLS (reader unblocked in 0.1 ms; `close()` from another thread blocked 1.76 s on the same connection).
* **Not exercised:** real proxies, SOCKS, the browser extension/native host path, the Tk UI itself (I measured the engine calls the UI makes, not rendering), and real CDN `If-Range` behavior.
* **Latency definitions:** "blocks the caller" = wall time inside `task.pause()`; "data still arriving" = bytes still landing in chunk files after `pause()` (poll every 20 ms, 1 s of silence = quiet); "first data after resume" = in-memory `task.downloaded` growing by 50 KB.

### Quick re-check commands

```bash
python pause_bench.py        <tree> 300000 8   # pause/resume latency
python expire_resume_bench.py <tree>           # 403 after pause, then resume
python restart_bench.py      <tree>            # split + restart integrity
python limit_bench.py        <tree>            # limit below 128 KiB/s
```
