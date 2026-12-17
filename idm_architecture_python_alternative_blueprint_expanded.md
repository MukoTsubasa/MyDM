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
