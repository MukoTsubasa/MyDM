> **Implementation status (19 December 2026):** the functional engine
> parity stages are complete. Per-area current status is tracked in
> [`PARITY_STATUS.md`](PARITY_STATUS.md); UI parity and DNS pinning are
> deferred at the user's request. The audit below is retained as history.

Several native features have their buttons, dialogs, options and underlying helper functions implemented, but their actual download-engine behavior is incomplete. This explains why the application can look like the Python version while behaving differently.

I compared the Python documentation, implementation, regression tests, native C++ implementation, and updated Edge extension. I also confirmed that your installed MyDM.exe is byte-for-byte identical to the staged native 1.0.2 executable in the project.

This is a source-level audit. I have not modified anything or performed downloads against your live database.

1. Overall parity assessment
Feature area	Native parity	Severity
Filename detection and resolution	🟠 Partial	Critical
File size detection and display	🟠 Partial	Critical
Add URL behavior	🟠 Partial	Critical
Browser download interception	🟠 Partial	Critical
Download File Info workflow	🟠 Partial	Critical
Automatic download starting	🟠 Partial	Critical
Error reporting and handling	🔴 Major gaps	Critical
Refresh download address	🔴 Major gaps	Critical
Automatic expired-link recovery	🟠 Partial	Critical
Queue admission and execution	🟠 Partial	Critical
Queue completion and failure rules	🟠 Partial	High
Scheduled downloads	🟠 Partial	High
Periodic synchronization queues	🔴 Missing runtime behavior	High
Dynamic download segmentation	🔴 Missing	High
Resume and connection changes	🟠 Partial	High
Temporary file management	🟠 Partial	High
Disk space protection	🟠 Partial	High
Duplicate download handling	🟠 Partial	High
Category and destination routing	🟠 Partial	High
Download progress windows	🟠 Partial	High
HTTP authentication and session recovery	🟠 Partial	High
File integrity verification	🟠 Partial	High
Settings enforcement	🟠 Partial	High
Media downloads	🟠 Partial	Medium
File management and Explorer integration	🟠 Partial	Medium
Scheduler interface	🟢 Substantially implemented	Medium
Basic speed limiting	🟢 Implemented	Low
Basic multithreaded downloading	🟢 Implemented	Low
Grabber projects	🟢 Substantially implemented	Low
Legend: 🔴 Missing or substantially incomplete · 🟠 Partially implemented · 🟢 Core functionality implemented.

2. Filename detection and resolution
Priority: Critical

This is one of the more significant discrepancies.

Python behavior
The Python download engine resolves the actual filename using multiple sources:

Explicit filename supplied by the user.
HTTP Content-Disposition header.
UTF-8 encoded filename* header.
Final URL after redirects.
Original URL.
Response MIME type.
Actual file signature where applicable.
Filename sanitization and collision handling.
Most importantly, Python performs filename resolution during download preparation, even if the Add URL preview hasn't finished.

For example:

Original URL:
https://example.com/download?id=12345

Server response:
Content-Disposition: attachment; filename="Movie.mp4"
Content-Length: 2147483648
Python can consequently display:

Movie.mp4                         2.00 GB
rather than:

download                         Unknown
Native behavior
The native build already contains a reasonably comprehensive filename resolver in native/link_parity.h.

However, its integration is incomplete.

Rule	Python	Native
Respect manually entered filename	Yes	Yes
Decode URL-encoded filenames	Yes	Yes
Read Content-Disposition during preview	Yes	Yes
Handle UTF-8 filename headers	Yes	Implemented resolver
Resolve filename after redirects	Yes	Preview path
MIME-based extension inference	Yes	Partial
File signature detection	Yes	Preview path
Resolve again when preview hasn't finished	Yes	Missing equivalent in the normal transfer path
Distinguish automatic names from user-selected names throughout the job	Yes	Incomplete
Correct placeholder filenames during preparation	Yes	Incomplete
The actual problem
The native Add URL submission code effectively does this:

if (edit_value(state->name).empty())
    name = filename_from_url(url);
It then saves that filename into the database.

The Python implementation deliberately leaves an unresolved filename unset so that DownloadTask.prepare() can determine it from the server before downloading.

This difference can cause incorrectly named downloads when:

Add is pressed immediately after pasting a URL.
The server responds slowly.
The URL contains an opaque identifier.
The download passes through redirects.
A signed URL contains no useful filename.
The browser supplies an incomplete filename.
The download comes from batch import or another entry point.
Relevant source:

old-python-build/app/main.py:2994–3027
old-python-build/core/downloader.py:505–567
old-python-build/core/utils.py
native/main.cpp:6282–6305
native/main.cpp:6416–6487
native/link_parity.h:447–517
There is even a Python regression test specifically for this behavior:

test_start_before_preview_resolves_name_and_size_before_transfer
The native implementation needs equivalent end-to-end coverage.

3. File size capture, persistence and display
Priority: Critical

There are multiple disconnected size-detection mechanisms in the native build.

Python behavior
Python obtains file size through:

Browser capture metadata.
URL preview requests.
Download File Info requests.
HTTP range probing.
Content-Range total length.
Content-Length.
Download preparation.
Persisted download state.
Playlist size estimation for supported media.
The actual download task stores its total size and uses it for the download list, progress, remaining time and recovery.

Native behavior
The updated Edge extension can now collect and send size information. The native executable does not consistently retain that information.

Functionality	Native status
Detect size from response headers	Implemented
Detect size from browser download metadata	Implemented in extension
Send size to native host	Implemented in updated extension
Display size in Add URL preview	Implemented
Display size in Download File Info	Partial
Persist browser-supplied size in newly captured jobs	Missing
Persist Add URL preview size when creating a job	Missing
Show known size before the transfer starts	Inconsistent
Reuse known size across all dialogs	Incomplete
Distinguish exact and estimated sizes in native jobs	Incomplete
Persist actual size during download	Implemented
Where the information is lost
The native capture insertion includes:

url
filename
path
status
capture_id
headers
queue_position
description
source_url
category
created_at
prompt_kind
origin
But it does not include the captured file size.

The manual Add URL insertion similarly omits the preview size.

Consequently, a situation like this is possible:

Edge extension:       Movie.mp4 — 2.40 GB
Native host:          Capture accepted
MyDM download list:   Movie.mp4 — Unknown
The desktop application may only discover the size after a worker starts downloading.

Another issue: Download File Info probing
Python's Download File Info size probe runs in a background thread and can use the captured Referer and cookies.

Native performs its fallback size probe in the GUI prompt-processing path, before displaying the dialog. The visible call supplies the URL and Referer, but does not supply the captured cookies through that interface.

This can explain:

Slow appearance of Download File Info.
Missing sizes on authenticated websites.
Inconsistent size information between Edge and MyDM.
Unknown sizes for signed downloads.
Delayed information on slow servers.
Python's legacy enqueue path also did not directly persist every browser size hint. The important difference is that its preparation and interactive probing workflows supplied additional opportunities to resolve the metadata.

Relevant source:

old-python-build/app/main.py:251–303
old-python-build/app/main.py:464–497
old-python-build/core/downloader.py:348–403
extension/background.js:784–841
native/main.cpp:995–1018
native/main.cpp:1074–1101
native/main.cpp:9297–9324
4. Add URL behavior
Priority: Critical

The native Add URL dialog visually resembles the Python version, but several important rules differ.

Behavior	Python	Native
Automatically inspect pasted URL	Yes	Yes
Wait approximately 300 ms before probing	Yes	Yes
Automatically populate filename	Yes	Yes
Automatically display file size	Yes	Yes
Protect manually edited filename	Yes	Yes
Clear previous size when URL changes	Yes	Missing equivalent reset
Allow Add before preview finishes	Yes	Yes
Resolve missing metadata after early Add	Yes	Incomplete
Select queue	Yes	Yes
Specify threads	Yes	Yes
Specify speed limit	Yes	Yes
Specify source page	Yes	Yes
Use Add URL to refresh an existing download	Yes	Missing
Apply normal queue admission rules	Yes	Inconsistent
Automatically open progress after request	Yes	Depends on worker state
Prevent dialog closure from blocking on network preview	Background preview	Potential blocking join
4.1. Stale filename and size information
Python resets the size display when the URL changes:

self.preview_size.configure(text="Size: —")
Native schedules a new probe, but does not perform the same immediate reset in the URL-change handler.

If a previous URL successfully resolved and the next URL fails to resolve, information from the previous URL can remain visible.

That creates a risk of submitting the wrong automatically populated filename.

4.2. Add URL can bypass queue limits
Python uses:

self.engine.request_resume(task.id)
self.engine.start_requested(task.id)
The second method explicitly checks:

Global active download limit.
Selected queue's active download limit.
Stopped queue behavior.
Whether the individual download has permission to start.
Native Add URL calls:

app->start(id)
That function checks the global limit, but does not directly enforce the selected queue's active-file limit.

Example
Global download limit: 8
Video queue limit:     2
Currently downloading: 2 videos
Adding another video directly through Add URL may start a third download, even though the queue is supposed to allow only two.

The normal native Resume path uses a more appropriate admission mechanism. Add URL does not consistently use it.

4.3. Add URL cannot refresh an existing task
Python allows Add URL to supply a replacement URL to a task currently waiting for an address refresh.

Native always follows the new-download workflow.

This is particularly problematic for expired URLs and websites that require copying a fresh link manually.

Relevant source:

old-python-build/app/main.py:195–332
old-python-build/app/main.py:2994–3027
old-python-build/core/downloader.py:1909–1926
native/main.cpp:5768–5803
native/main.cpp:6392–6616
5. Browser capture and Download File Info
Priority: Critical

There are currently two distinct native browser workflows:

enqueue
and:

fileInfo
They behave differently.

Native automatic capture
Edge detects a download
          ↓
Extension sends enqueue
          ↓
Native messaging host persists a queued job
          ↓
Host acknowledges successful persistence
          ↓
Extension may cancel Edge's download
          ↓
Existing desktop window is notified, if present
Native interactive capture
Extension sends fileInfo
          ↓
Native messaging host persists an awaiting job
          ↓
Desktop app checks for awaiting jobs
          ↓
Download File Info appears
          ↓
Start / Later / Cancel
The interactive workflow exists, but automatic capture does not universally pass through it.

That distinction matters when trying to achieve IDM-like behavior.

5.1. Native host connection does not mean the desktop application is running
This remains a significant limitation.

The host can:

Connect to Edge.
Read settings.
Access the native database.
Persist downloads.
Acknowledge captures.
But it does not automatically launch the desktop application.

Its current implementation essentially performs:

HWND window = FindWindowW(...);

if (window)
    PostMessageW(window, WM_UPDATED, 0, 0);
If no desktop window exists, the capture can remain in SQLite without anything appearing on screen.

This is one explanation for an extension seeming to work while the application appears to do nothing.

5.2. Display File Info is incorrectly coupled to browser capture
Python's IPC synchronization publishes browser capture as enabled independently of the File Info dialog preference.

The native synchronization response derives:

enabled = show_file_info
The updated Edge worker respects that flag.

Therefore, disabling the Download File Info dialog can also disable automatic browser capture altogether.

The expected distinction is:

Setting	Expected behavior
Browser integration enabled	Capture eligible downloads
Show Download File Info enabled	Ask the user what to do
Show Download File Info disabled	Automatically process eligible downloads
Browser integration disabled	Leave downloads in Edge
These are separate decisions, but native currently combines some of them.

5.3. Browser captures do not consistently inherit configured threads
Python's engine determines the connection count using the configured default and applicable host rules.

Native's ordinary captured-job insertion does not explicitly supply a thread count, leaving the database default of eight.

Per-host limitations still exist during native segmentation, but a different user-configured default is not consistently inherited by captured jobs.

5.4. Duplicate behavior differs between capture paths
Python has a shared duplicate-selection workflow for interactive additions.

Native automatic capture allocates a unique output name before saving the job. Its regular capture path does not go through the same interactive duplicate-resolution process as Add URL.

This can result in numbered filenames where the user expected to choose between:

Overwrite.
Download under another name.
Cancel.
Potentially refresh the existing download.
Relevant source:

old-python-build/app/ipc.py:161–251
old-python-build/app/main.py:2884–2936
native/main.cpp:7171–7219
native/main.cpp:7242–7255
native/main.cpp:7404–7440
native/main.cpp:7608–7619
extension/background.js:1045–1119
The updated Edge extension has improved the capture side substantially. These remaining discrepancies belong primarily to the desktop and native messaging host.

6. Error handling and reporting
Priority: Critical

This is probably the largest behavioral regression after address refresh.

Python error classification
Python maintains a human-readable error message and a machine-readable error code.

Examples include:

Error code	Meaning
NEEDS_REFRESH	Expired or forbidden download address
AUTH_REQUIRED	Authentication required
HTTP_FATAL	Permanent HTTP failure
RANGE_416	Invalid or obsolete resume range
HTTP_RETRYABLE	Temporary server failure
SERVER_BUSY	Server connection limitation
Other classified errors	Network, range and local failures
These help the application decide whether to retry, refresh, restart or notify the user.

Native error handling
Native contains HTTP classification helpers, retry handling and range validation.

However, its persistent job update path primarily stores:

status
done
size
validator
started_at
last_attempt_at
The regular job update does not persist an equivalent detailed failure reason and error code.

Different failures can consequently become the same generic:

Error
Missing or incomplete behavior
Error-handling feature	Native status
Persist detailed failure message	Missing from normal job status updates
Persist machine-readable failure reason	Missing from normal job status updates
Display filename-specific download failure dialog	Missing equivalent workflow
Display actual reason for failed download	Incomplete
Offer address refresh after failed Resume	Missing
Suppress duplicate error dialogs for the same failure	Missing equivalent workflow
Distinguish network failure from expired URL when recovering	Partial
Distinguish server refusal from excessive connections	Partial
Retry transient network errors	Implemented
Respect retry delay information	Implemented in transfer paths
Queue-level retry limits	Implemented
Close progress and show actionable failure	Incomplete
Python's actual failure dialog
Python explicitly implements:

Download failed

Movie.mp4 failed to resume.

HTTP Error 403: Forbidden

Refresh its download address from the original page?

                         Yes    No
For ordinary failures, when processing an open progress dialog, it closes the progress window and presents the actual failure detail.

The native application lacks this equivalent recovery workflow.

Relevant source:

old-python-build/core/downloader.py:964–1004
old-python-build/core/downloader.py:1108–1133
old-python-build/app/main.py:2798–2815
old-python-build/app/main.py:2950–2969
native/http_parity.h:51–87
native/main.cpp:1105–1139
native/main.cpp:5734–5765
7. Refresh download address
Priority: Critical — major missing workflow

This is a particularly important difference because the native application already has a menu item and waiting window for this feature.

They do not perform the same operation as Python.

Python behavior
When the user selects Refresh download address:

Identify the existing download.
Check whether a source page is available.
Ask for the original download page if it is missing.
Confirm that MyDM should open the page.
Pause a queued task while waiting.
Open the original page in the browser.
Display a waiting window.
Wait for the user to initiate the download again.
Intercept the fresh browser capture.
Confirm that the capture came from the original source page.
Compare filename and file size.
Automatically accept an exact match.
Ask for confirmation if the match is uncertain.
Update the existing download address.
Update the session information.
Resume the original download.
Preserve compatible existing download progress.
Python can also accept a manually supplied replacement through Add URL.

Native behavior
The native implementation:

Finds the original page or asks the user for it.
Displays a waiting window.
Starts a background worker.
Downloads the HTML of the original page.
Searches for matching links.
Probes possible replacements.
Updates the URL if it finds a suitable candidate.
Closes the waiting window.
Missing functionality
Refresh feature	Native
Open original page in Edge	Missing from this workflow
Wait for fresh extension capture	Missing
Receive fresh browser session information for the existing job	Missing
Claim matching manual Add URL submissions	Missing
Match replacement by original browser page	Missing interactive workflow
Match replacement by filename and size	Missing interactive workflow
Confirm ambiguous replacement	Missing
Handle unrelated captures separately while waiting	Missing
Automatically resume after successful manual refresh	Missing from the manual completion handler
Report that no replacement was found	Missing from the manual completion handler
Confirm successful address replacement	Missing from the manual completion handler
Background HTML link discovery	Implemented
Validate replacement before reusing partial bytes	Implemented
Why this matters
Many modern websites generate download URLs through:

JavaScript.
Logged-in browser sessions.
Temporary download tokens.
Browser cookies.
Redirect chains.
Expiring CDN addresses.
User interaction.
Downloading the source page's HTML will not necessarily reproduce any of those operations.

The native feature is effectively an automatic source-page link scanner presented through the interface of an interactive refresh feature.

There is also a specific implementation problem:

refresh_expired_link(...);
PostMessageW(..., WM_REFRESH_DONE, 0, 0);
The return value is ignored.

The completion handler closes the waiting window and refreshes the interface regardless of success or failure.

That means a failed refresh can look identical to a successful refresh.

Relevant source:

old-python-build/app/refresh_wait.py:21–53
old-python-build/app/main.py:3134–3247
old-python-build/app/ipc.py:221–235
old-python-build/core/downloader.py:1312–1320
native/main.cpp:5666–5732
native/main.cpp:11644–11649
native/main.cpp:12232–12290
8. Automatic expired-link recovery
Priority: Critical

Python and native both support automatic link recovery, but their triggering rules differ.

Python
Python attempts automatic address refresh when:

self.error_code in ("NEEDS_REFRESH", "AUTH_REQUIRED")
and:

A source page exists.
Automatic refresh has not already been attempted for the current attempt.
Native
Native currently checks:

if (row.status == L"error" &&
    !app->shutdown &&
    !stop &&
    refresh_expired_link(...))
The important difference is that native checks the general error status.

It does not use the same detailed error classification to decide whether address refresh is appropriate.

Consequences
The native application can attempt link discovery after errors that have little to do with an expired URL, assuming a usable Referer is available.

Examples include:

File-writing failure.
Insufficient disk space.
Invalid download response.
Temporary network failure.
Permanent missing file.
Exhausted retries.
It also relies on the Referer header for its refresh source, whereas Python's task-level recovery explicitly tracks source_url.

A captured source page and a Referer are not necessarily identical.

Server connection limitation detection
Python checks whether other download connections are still transferring data before treating certain HTTP refusals as evidence that a link has expired.

Native has this capability in its helper:

classify_http(status, peer_progress)
However, the principal redirect/transfer calls I found use:

classify_http(status)
The optional peer-progress parameter defaults to false.

This means the native helper exists, but the actual transfer path does not consistently provide the information necessary to distinguish an expired link from server connection pressure.

There is also a documentation discrepancy: the Python README describes 403/429 discrimination, while the actual Python segment handler applies its peer-progress refusal test to 403/410 and handles 429 through retry logic.

The implementation should be the reference here.

One native improvement worth preserving
Native is stricter about retaining existing partial bytes after a replacement URL is found. It checks the validator and known content lengths before preserving progress.

That protection should remain when implementing the missing interactive refresh workflow.

9. Queueing and download execution
Priority: Critical

The native build has a substantial queue system, but some essential runtime rules are inconsistent.

9.1. Queue processing may remain inactive after application startup
I found the following native state:

bool queue_running = false;
The queue advancement function begins with:

if (!app->queue_running || app->shutdown)
    return;
The application timer and native capture notification both call advance_queue().

However, I could not find an initial startup assignment that reliably restores this global processing flag from the persisted running queues.

Several manual actions explicitly set it to true.

Potential consequence
Open MyDM
    ↓
Receive an automatic browser capture
    ↓
Job successfully enters SQLite as queued
    ↓
Application refreshes
    ↓
Queue processing returns because queue_running is false
    ↓
Download remains queued
This is a high-priority source-level finding requiring a runtime reproduction.

It could explain why a download appears in MyDM but does not begin until another action is performed.

9.2. Starting a single download
Python distinguishes between:

Starting one individual download.
Starting an entire queue.
Resuming a stopped queue.
Waiting for an available slot.
Native now supports the individual resume override in several places.

However, this is inconsistent across entry points.

Entry point	Native behavior
Selected download Resume	Uses individual admission mechanism
Download File Info Start	Uses individual admission mechanism
Add URL	Calls direct start first
Automatic browser enqueue	Creates regular queued job
Batch start	Uses separate queue handling
Progress window Start	Has its own entry path
All entry points should ultimately follow a consistent admission policy.

9.3. Completed download queue membership
Python explicitly detaches completed ordinary downloads from their queue:

task.queue_name = ""
task.queue_id = None
task.queue_position = None
The completed job remains in download history.

Native excludes completed jobs from several scheduler queries, but its standard completion update does not clear the stored queue membership.

That is a difference between:

Hiding a completed job from the queue interface.
Actually removing its queue membership.
This can affect future queue management, membership accounting, redownload and migration behavior.

9.4. Failed downloads at the bottom
Python explicitly moves permanently failed jobs to the bottom of the persisted queue and synchronizes the remaining positions.

Native's Scheduler query sorts errors to the bottom visually.

That part exists.

However, the regular native error-transition path does not perform the equivalent persistent failed-job repositioning.

The distinction becomes important after:

Restarting.
Resuming a failed job.
Reordering files.
Reassigning queues.
Retrying failed items.
9.5. Queue flags and persisted state
The native implementation stores:

Queue position.
Queue running state.
Manual-stop state.
Resume override.
Retry count.
Next retry time.
Schedule firing information.
This is good progress.

The remaining issue is consistently applying those values throughout the GUI and worker lifecycle.

Relevant source:

old-python-build/core/downloader.py:1619–1667
old-python-build/core/downloader.py:1874–1926
old-python-build/core/downloader.py:2040–2097
native/main.cpp:935–979
native/main.cpp:2486
native/main.cpp:5768–5803
native/main.cpp:5908–6075
native/main.cpp:9725–9731
10. Scheduler and periodic synchronization
Priority: High

The native Scheduler is one of the areas where the interface is considerably further along than the runtime.

Already implemented
Named queues.
Queue creation and renaming.
Maximum simultaneous downloads.
One-time scheduling.
Weekday scheduling.
Start and stop times.
Startup schedule preference.
Queue retry configuration.
Ordered file list.
Drag-and-drop queue ordering.
Removing files from queues.
Manual stop state.
Persisted schedule firing state.
Major missing feature: periodic synchronization
Python has a functional synchronization system.

For synchronization queues:

A completed file remains associated with the queue.
A next-check
MyDM — Python vs Native Feature Parity Audit
You're right. There are significant behavioral discrepancies between the Python application and the current native build. These go beyond missing buttons or differences in appearance.

The native application has reproduced many of Python's interfaces, but several underlying download rules, decision paths, recovery mechanisms and user interactions are either incomplete or disconnected from those interfaces.

In some cases, a native function exists specifically to reproduce a Python feature, but the actual download engine never calls it.

I compared:

The original Python application source and its tests.
The Python documentation, optimization guides, architecture documents and queue refinement plans.
The current C++ native source, including its engine, database, dialogs and browser integration.
The updated Edge extension.
The existing native parity documentation.
I also verified that the installed MyDM.exe matches the repository's staged 1.0.2 native executable by SHA-256 hash. This is a source-level audit of that build lineage, rather than a live execution test of every feature.

No files were modified during this audit.

1. Executive summary
Feature area	Native parity	Severity
Filename detection	🟡 Partial	Critical
File size capture and display	🟡 Partial	Critical
Add URL behavior	🟡 Partial	Critical
Browser capture workflow	🟡 Partial	Critical
Download File Info dialog	🟡 Partial	High
Download error handling	🔴 Major gaps	Critical
Refresh download address	🔴 Major gaps	Critical
Automatic expired-link recovery	🟡 Partial	Critical
Queue admission and execution	🟡 Partial	Critical
Periodic synchronization	🔴 Missing execution logic	High
Retry behavior	🟡 Partial	High
Dynamic connection management	🔴 Major gaps	High
Pause and resume	🟡 Partial	High
Partial-file recovery	🟡 Different implementation	High
Category routing	🟡 Partial	High
Duplicate handling	🟡 Partial	High
Download progress window	🟡 Partial	High
Completion behavior	🟡 Partial	Medium
Checksum verification	🟡 Partial	High
Settings enforcement	🟡 Partial	High
File management	🟡 Partial	Medium
Media downloading	🟡 Partial	Medium
Scheduler interface	🟢 Substantially implemented	Medium
Basic download engine	🟢 Substantially implemented	—
Browser capture security	🟢 Improved in several areas	—
The most important finding is that visual parity has progressed further than functional parity.

2. Filename detection and resolution
What Python does
Python has a multi-stage filename resolution pipeline.

When a URL is added, it considers:

A filename explicitly supplied by the user.
The server's Content-Disposition header.
Encoded filename* values.
The final URL after redirects.
The original URL.
The response MIME type.
The actual file signature, where available.
Filename sanitization.
Existing file and download-list collisions.
Importantly, Python can resolve a filename during download preparation, even if the initial Add URL preview has not completed.

Example
A user pastes:

https://example.com/download?id=147892
The server responds with:

Content-Disposition: attachment; filename="Video Editor Setup.exe"
Content-Length: 524288000
Python can resolve the download to:

Video Editor Setup.exe
500 MB
Even when the user starts the download before the preview finishes.

What native does
Native has a reasonably comprehensive filename resolver in native/link_parity.h.

Its Add URL preview also reads:

Content-Disposition
Final URL
Original URL
MIME type
Initial response bytes
However, the preview and actual download preparation are not consistently connected.

Missing or incomplete behavior
Rule	Python	Native
Resolve filename during URL preview	Yes	Yes
Respect manually entered filename	Yes	Yes
Resolve again during actual preparation	Yes	Incomplete
Start before preview finishes safely	Yes	Incomplete
Recover from a failed preview during preparation	Yes	Incomplete
Correct a URL-derived placeholder name	Yes	Incomplete
Apply content-based extension detection consistently	Yes	Preview-dependent
Use the authoritative filename for subsequent decisions	Yes	Inconsistent
The native submission handler immediately chooses a filename:

std::wstring name = safe_download_name(edit_value(state->name));

if (edit_value(state->name).empty())
    name = filename_from_url(url);
It then persists the filename and destination.

There is no equivalent complete second-stage filename resolution in the ordinary native transfer path.

Consequences
Downloads can retain names such as:

download.bin
download
file
index.php
get
master
Even when the server supplies the proper filename.

This can also affect category assignment, duplicate detection and the final file extension.

Severity: Critical

Source references:

old-python-build/app/main.py:251–315
old-python-build/core/downloader.py:505–567
old-python-build/tests/test_engine.py — test_start_before_preview_resolves_name_and_size_before_transfer
native/main.cpp:6213–6305
native/main.cpp:6416–6487
native/link_parity.h:506–517
3. File size capture and display
This is one of the clearest discrepancies.

Python behavior
Python determines file size through multiple stages:

Add URL preview.
Browser-supplied metadata.
Download File Info background probing.
HTTP range probing.
Actual download preparation.
Response validation during transfer.
For range responses, Python extracts the complete file size.

For example:

HTTP/1.1 206 Partial Content
Content-Range: bytes 0-0/524288000
Content-Length: 1
The correct displayed size is:

500 MB
Not one byte.

Python also uses known file size when matching a replacement download address.

Native behavior
The updated extension now captures and sends size information, including browser metadata and response-derived information.

However, the native application does not consistently retain that information.

The native capture database insert contains:

url
filename
path
status
capture_id
headers
queue_position
description
source_url
category
created_at
prompt_kind
origin
It does not insert the supplied file size.

The manual Add URL database insertion has the same omission.

The native database already has a size column. The issue is that these creation paths do not populate it from the available metadata.

Missing behavior
Situation	Current native behavior
Extension knows file size	Size may be discarded by native
Add URL preview knows file size	Size not carried into the initial job record
Download added for later	Can remain without its known size
Download waiting in queue	Can remain unknown until transfer
Browser supplies authenticated size information	Native may attempt a separate probe instead
File Info opens	May perform another network request
Refresh address matching	Does not use Python's interactive name-and-size matching workflow
Another important difference
Python's File Info dialog performs its size probe in a background thread and can include the captured Referer and cookies.

The native File Info processing calls its size probe before opening the dialog, from the GUI processing path. It supplies the URL, Referer and proxy state.

That can result in:

Delayed File Info dialogs.
Failed size detection on authenticated links.
Unnecessary repeated network requests.
Unknown sizes despite the browser already knowing the answer.
One qualification: Python's ordinary IPC enqueue path also did not universally persist browser-supplied size hints. Carrying those hints through every native workflow would improve upon Python as well as restore its more reliable preparation behavior.

Severity: Critical

Source references:

old-python-build/app/main.py:251–305, 464–497
old-python-build/app/capture.py:98–110
old-python-build/core/downloader.py:348–403
native/main.cpp:995–1018
native/main.cpp:1075–1100
native/main.cpp:9297–9324
extension/background.js:784–841, 1098–1119
4. Add URL behavior
The native Add URL dialog looks similar to Python's, but its underlying behavior differs considerably.

Python's expected workflow
Open Add URL
       ↓
Enter URL
       ↓
Automatically inspect URL
       ↓
Resolve filename and size
       ↓
Respect manually edited filename
       ↓
Resolve destination and category
       ↓
Check duplicates
       ↓
Create download task
       ↓
Apply queue and concurrency rules
       ↓
Open progress dialog
       ↓
Download
If the preview is unfinished, download preparation resolves the missing metadata.

Native discrepancies
4.1 Starting before the preview finishes
Native immediately accepts the current filename field or URL-derived fallback.

It does not reliably defer unresolved filename decisions to the download engine.

4.2 Previous URL metadata can remain visible
Python resets the size label when the URL changes and uses preview tokens to discard stale results.

Native rejects responses belonging to outdated URLs, which is good, but it does not immediately clear all previously displayed automatic information when a new URL is entered.

A failed second probe can therefore leave misleading information visible.

4.3 Closing the dialog can wait for the network worker
Native joins its preview worker when destroying the Add URL window.

A slow or unresponsive probe could delay closing the dialog.

Python uses a background-thread result queue without requiring the dialog to wait for that worker before disappearing.

4.4 Incorrect queue admission path
This is a particularly important discrepancy.

Python uses:

self.engine.request_resume(task.id)
self.engine.start_requested(task.id)
That verifies both:

Global simultaneous-download limits.
The selected queue's simultaneous-download limit.
Native directly calls:

app->start(id)
The direct native start function checks the global limit, but does not enforce the individual queue's active-file limit.

For example:

Global simultaneous downloads: 8
Queue simultaneous downloads: 2
Currently downloading in queue: 2
Adding another URL to that queue through this path can potentially start a third download.

The ordinary native Resume command has a better admission path. The problem is inconsistent use of that path.

4.5 Refresh-address integration is missing
Python's Add URL dialog can provide a replacement address to a download waiting for refresh.

Native treats it as an ordinary new download.

4.6 Destination resolution differs
Python resolves the initial category destination before adding the job.

Native's manual submission passes the application's main folder into duplicate and output resolution, with additional category routing occurring elsewhere.

This means the duplicate check and initial destination decision can happen differently.

Severity: Critical

Source references:

old-python-build/app/main.py:195–332, 2994–3027
old-python-build/core/downloader.py:1874–1926
native/main.cpp:5768–5804
native/main.cpp:6392–6487
native/main.cpp:6564–6616
5. Browser download capture and File Info behavior
The updated extension can only address part of this workflow. Several remaining issues are on the desktop side.

5.1 Captures do not automatically launch the application
The native messaging host can accept a capture, save the download and acknowledge it.

However, after saving the job, it looks for an already existing desktop window:

HWND window = FindWindowW(L"MyDMNativePreview", nullptr);

if (window)
    PostMessageW(window, WM_UPDATED, 0, 0);
If the desktop application is closed, this does not launch it.

Consequently:

Edge sends download
       ↓
Native host saves download
       ↓
Edge receives acknowledgement
       ↓
Desktop application may remain closed
       ↓
Download waits in database
This helps explain why an extension can report that MyDM is connected while the application itself does not appear.

5.2 Automatic capture and File Info are separate paths
The updated extension's automatic download handler sends an enqueue request.

The native host handles enqueue by creating a queued job.

The fileInfo action, by comparison, creates an awaiting job that is processed through the Download File Info dialog.

These are separate workflows.

The existence of a File Info dialog does not mean ordinary automatic browser captures will display it.

Python likewise had separate capture endpoints, so this distinction should be resolved explicitly when defining the intended IDM-style behavior.

5.3 Disabling File Info can disable automatic capture
Python's browser policy synchronization reports capture as enabled independently of whether the File Info dialog is displayed.

Native currently derives the synchronized capture enabled value from show_file_info.

This creates a problematic relationship:

Setting	Intended behavior	Current native implication
Show File Info enabled	Capture and prompt	Capture enabled
Show File Info disabled	Capture without prompting	Automatic capture can become disabled
Browser integration disabled	Do not capture	Needs independent control
Python explicitly supports bypassing the File Info prompt and starting the download.

5.4 Browser captures may ignore the configured default thread count
Python selects the connection count from engine defaults and per-host rules.

Native's capture insertion does not supply the configured connection count. It relies on the database column's default of eight.

Per-host restrictions are still applied later, but the user's global connection preference is not consistently inherited at creation.

5.5 Browser capture size persistence
As covered earlier, the updated extension can supply a known file size, but native does not store it on initial capture.

5.6 Duplicate behavior
Automatic native captures use a unique-output path mechanism.

They do not necessarily pass through the same interactive duplicate resolution used by Add URL and File Info.

That creates inconsistent behavior between different ways of adding the same file.

Severity: Critical

Source references:

old-python-build/app/ipc.py:161–251
old-python-build/app/main.py:2884–2936
native/main.cpp:7171–7255
native/main.cpp:7404–7440
native/main.cpp:7608–7619
extension/background.js:1045–1120
6. Download error handling
This is one of the largest functional gaps.

Python preserves meaningful download errors
Python classifies failures into machine-readable categories.

Error	Python classification
HTTP 403	Expired link or connection limit
HTTP 410	Expired link or connection limit
HTTP 401	Authentication required
HTTP 407	Proxy authentication required
HTTP 404	Fatal HTTP error
HTTP 416	Invalid range
HTTP 429	Retryable HTTP error
HTTP 5xx	Retryable HTTP error
Invalid Content-Range	Range failure
Disk write failure	Storage-related failure
Checksum mismatch	Verification failure
Unexpected file size	Integrity failure
Network exception	Appropriate error detail
Python stores both the error detail and error classification.

It can then decide what the application should do.

Python's user-facing behavior
When a download fails while its progress dialog is open, Python closes that progress dialog and displays an error message.

For a normal failure:

Download failed

Example.zip could not be downloaded.

[Actual failure reason]

For a failed resume with a known source page:

Download failed

Example.zip failed to resume.

[Actual failure reason]

Refresh its download address from the original page?

Yes / No

Python also tracks previously displayed errors to prevent the same notification appearing repeatedly.

Native behavior
Native contains HTTP classification helpers and meaningful internal transport outcomes.

However, ordinary job persistence largely records:

status = error
done = ...
size = ...
validator = ...
The detailed error classification is not consistently propagated into the persisted job and GUI workflow.

Missing behavior
Detailed persistent failure reason.
Persistent machine-readable error code.
Python-equivalent download failure dialog.
Failed-resume-specific error prompt.
Automatic offer to refresh a failed download.
Error notification deduplication equivalent to Python.
Detailed distinction between authentication, expiry, storage and network failures at the UI level.
Consistent recovery actions based on the failure category.
Native does support error sounds and an Error status. Those are not substitutes for the original recovery workflow.

Severity: Critical

Source references:

old-python-build/core/downloader.py:964–1004, 1113–1130
old-python-build/app/main.py:2798–2815, 2950–2969
native/http_parity.h:52–85
native/main.cpp:1105–1140, 5734–5765
7. Refresh download address
This is probably the most significant missing user-facing feature.

The native application has a Refresh download address command and a waiting window.

However, it does not perform the same operation as Python.

Python's full workflow
When the user selects Refresh download address:

Verify that the download is in an appropriate state.
Determine its original source page.
Ask the user for the original page if missing.
Explain what will happen.
Pause the queued job if necessary.
Enter a dedicated refresh-waiting state.
Open the original page in the browser.
Wait for the user to initiate the download again.
Intercept incoming extension captures or an Add URL replacement.
Verify that the capture originates from the correct page.
Compare the filename and file size.
Automatically accept an exact match.
Ask for confirmation when the identity is uncertain.
Update the existing task's URL and session information.
Resume the original task.
Preserve compatible partial download data.
Handle unrelated captures separately.
Python's exact-match rule
The original refresh system checks:

Matching original page
        +
Matching filename
        +
Matching known file size
This is important for sites that provide multiple downloads from one page.

Native's current workflow
Select Refresh download address
        ↓
Get source page or Referer
        ↓
Show waiting window
        ↓
Fetch source-page HTML internally
        ↓
Search for matching links
        ↓
Probe candidate links
        ↓
Replace URL if a suitable candidate exists
        ↓
Close waiting window
Missing functionality
Refresh feature	Python	Native
Ask for missing original page	Yes	Yes
Open original page in browser	Yes	Missing
Wait for user to download again	Yes	Missing
Receive replacement browser capture	Yes	Missing
Receive replacement through Add URL	Yes	Missing
Match capture against original page	Yes	Missing interactive path
Compare filename and size	Yes	Missing interactive path
Confirm uncertain replacement	Yes	Missing
Obtain fresh browser session data	Yes	Missing interactive path
Reuse existing download task	Yes	Partial
Automatically resume after manual refresh	Yes	Missing from refresh completion handler
Handle unrelated captures separately	Yes	Missing
Report unsuccessful refresh to user	Interactive workflow	Incomplete
The native manual worker calls refresh_expired_link() but discards its return value.

Its completion handler closes the waiting window and refreshes the list. It does not explicitly resume the job or explain why refreshing failed.

Why this matters
Internal HTML scanning cannot reliably handle:

JavaScript-generated download links.
Logged-in websites.
Expired browser sessions.
CAPTCHA-protected downloads.
Temporary CDN tokens generated after clicking.
Websites requiring user interaction.
Downloads initiated by forms.
Sites issuing a new session-specific URL.
Python's browser-assisted workflow exists precisely for those situations.

Severity: Critical

Source references:

old-python-build/app/refresh_wait.py:21–53
old-python-build/app/main.py:3134–3247
old-python-build/app/ipc.py:232–235, 325–330
native/main.cpp:5666–5731
native/main.cpp:11644–11649
native/main.cpp:12232–12290
8. Automatic expired-link recovery
Native does implement automatic link recovery, but there is a critical difference in when it is attempted.

Python
Python attempts automatic refresh when:

self.error_code in ("NEEDS_REFRESH", "AUTH_REQUIRED")
And:

A source URL exists.
Automatic recovery has not already been attempted for that attempt.
The download has not been canceled.
Native
Native currently checks:

if (row.status == L"error" &&
    !app->shutdown &&
    !stop &&
    refresh_expired_link(app, row, db, stop))
This means any terminal error can enter automatic refresh, provided a suitable Referer exists.

Potentially including:

Insufficient disk space.
File access failure.
An unavailable destination.
A server error.
A network interruption.
A genuinely deleted file.
An invalid response.
These are not necessarily expired links.

Native's automatic refresh also directly reads the stored Referer header, while Python principally uses the task's source URL.

A row can therefore have a stored source page but lack the specific header expected by the native automatic recovery function.

What native does correctly
Native has stronger safeguards when retaining partially downloaded data after a replacement.

It checks the response validator and known lengths before retaining old bytes.

That behavior should be preserved when restoring the missing Python workflow.

Severity: Critical

9. Connection limits versus expired links
Python contains a specific optimization for servers that restrict simultaneous connections.

Imagine a download using eight connections.

Connection 1: Downloading
Connection 2: Downloading
Connection 3: Downloading
Connection 4: Downloading
Connection 5: HTTP 403
Connection 6: HTTP 403
Connection 7: HTTP 403
Connection 8: HTTP 403
Python recognizes that the URL may still be valid because other connections are successfully receiving data.

It checks:

Other active segments.
Open responses.
Recent successful data reception.
If sufficient evidence exists, the refusal is treated as a busy server rather than an expired download.

The affected connection backs off and retries.

Native discrepancy
Native has a suitable classification helper:

classify_http(int status, bool peer_progress = false)
However, the actual request execution paths call it without supplying the live peer-progress information.

Consequently, the helper's ability to distinguish relevant refusals from expiry is not fully integrated.

One correction to the older documentation: although it describes 403/429 discrimination, the Python segment implementation specifically applies its peer-progress check to 403/410, while 429 follows the retryable path.

Severity: High

Source references:

old-python-build/core/downloader.py:806–844, 964–977
native/http_parity.h:58–69
native/download_redirect.h:903, 1648–1651
10. Queue management and scheduling
Native has substantial queue infrastructure, but several important Python rules are missing or inconsistently enforced.

10.1 Queue startup and automatic execution
The native application initializes its in-memory queue execution flag as:

bool queue_running = false;
Its main queue processor begins with:

if (!app->queue_running || app->shutdown)
    return;
This check occurs before scheduled start processing.

A browser capture posts an update notification, but that notification does not itself enable queue execution.

This creates a potential failure mode:

Desktop application opens
        ↓
Queue execution flag is false
        ↓
Browser submits download
        ↓
Download saved as queued
        ↓
Application refreshes
        ↓
Queue processor returns immediately
This is a high-priority source-level finding that needs runtime verification.

It may also prevent startup schedules from being evaluated until another action activates queue processing.

10.2 Completed jobs should leave ordinary queues
Python explicitly removes completed downloads from ordinary queues while retaining them in download history.

Main download list:
    Example.zip — Completed

Queue:
    Example.zip — Removed from membership
Python also clears its queue identity and queue position.

Native excludes completed jobs from several queue queries, but its normal completion update does not clear the underlying membership in the same way.

This is a difference between hiding completed members and actually detaching completed members.

10.3 Failed jobs should move to the bottom
Python explicitly moves permanently failed jobs to the bottom of their queue after retries have been exhausted.

Native's Scheduler query sorts error jobs to the bottom visually.

However, the native terminal error transition does not perform the same persistent queue-position update.

The displayed order and actual persisted order can therefore differ.

10.4 Selected download overrides
Native has implemented a good selected-job override mechanism:

Start one job without starting its stopped queue.
Preserve queue running state.
Respect queue and global limits through ordinary queue admission.
Persist the resume override.
However, Add URL bypasses this mechanism when directly starting a job.

10.5 Queue retry counts
Native has implemented the ordinary queue retry sequence:

30 seconds
60 seconds
120 seconds
240 seconds
This broadly matches Python.

The missing part is the richer error context and resulting user-facing decisions.

10.6 Existing queue functionality
The following features are substantially present:

Named queues.
Queue creation and renaming.
Queue deletion.
Per-queue simultaneous-download limits.
Queue start and stop.
Manual-stop state.
Queue ordering.
Scheduler drag-and-drop.
Daily schedules.
One-time schedules.
Startup schedule infrastructure.
Persistent queue positions.
Per-queue retry settings.
These should be retained while correcting execution behavior.

Severity: Critical

Source references:

old-python-build/core/downloader.py:1619–1667, 1874–1926
native/main.cpp:935–978, 2486–2487
native/main.cpp:5734–5804
native/main.cpp:5908–5972
native/main.cpp:9725–9731
native/main.cpp:11650–11656
11. Periodic synchronization queues
This is a clear example of a feature that exists in the native interface without its corresponding complete engine behavior.

Python
Python supports synchronization queues.

Unlike ordinary queues, completed synchronization jobs remain associated with their queue.

At the configured interval, Python checks whether the remote file has changed.

It can use:

ETag
Last-Modified
If-None-Match
If-Modified-Since
Remote file size
Existing file information
The engine stores the next synchronization check and performs periodic checks automatically.

Example
Queue: Daily Reports
Synchronization interval: 3600 seconds

09:00 — Download report.xlsx
10:00 — Check remote file, unchanged
11:00 — Check remote file, changed
11:00 — Process updated file
Native
The Scheduler contains:

Periodic synchronization checkbox.
Synchronization interval.
Saving and restoring the setting.
However, I could not find the equivalent active engine loop that:

Retains completed synchronization members appropriately.
Persists the next check time.
Retrieves due synchronization jobs.
Performs conditional remote checks.
Handles unchanged responses.
Processes changed files.
Reschedules successful and failed checks.
The native Scheduler also generally excludes completed jobs from its membership query.

The synchronization controls currently overstate the implemented functionality.

Severity: High

Source references:

old-python-build/core/downloader.py:1621–1632, 2097–2173
old-python-build/tests/test_grabber_and_sync.py
native/main.cpp:9740–9751, 9833–9836
native/ui_windows.h:2903–2912
12. Download engine and dynamic segmentation
The native application supports multithreaded downloading, but it does not reproduce all of Python's dynamic behavior.

Python's connection allocation
Python supports:

Initial segment creation.
Dynamic splitting of the largest remaining segment.
Reusing idle connections.
Recovering failed segments.
Repartitioning resumed downloads.
Maintaining completed byte prefixes.
Adjusting connection counts on resume.
Tail-friendly segment splitting.
Example
A four-connection download reaches this state:

Connection 1: ████████████████████ 100%
Connection 2: ████████████████████ 100%
Connection 3: ████████████████████ 100%
Connection 4: ████████░░░░░░░░░░░░  40%
Python can divide the remaining work on connection four among available workers.

This helps prevent a slow final segment from determining the entire download duration.

Native behavior
Native creates an initial segment layout and starts workers against those segments.

I could not find an equivalent live largest-segment splitting and idle-worker reassignment loop in the production native engine.

Native additionally requires certain conditions for its segmented path:

Minimum 512 KiB total size.
Maximum 100 GiB total size for that segmented path.
Suitable validator.
Sufficient available storage.
At least two eligible connections.
Otherwise, it can fall back to single-stream downloading.

Engine capability	Python	Native
Multiple connections	Yes	Yes
Initial range partitioning	Yes	Yes
Dynamic midpoint splitting	Yes	Missing production integration
Idle-worker reassignment	Yes	Incomplete
Tail optimization	Yes	Incomplete
Resume with different connection count	Yes	Incomplete
Repartition existing partial data	Yes	Incomplete
Per-host connection limits	Yes	Yes
Global speed limiter	Yes	Yes
Per-download speed limiter	Yes	Yes
Validator-based resume protection	Yes	Yes
Severity: High

Source references:

old-python-build/core/downloader.py:505–653, 854–963
old-python-build/tests/test_engine.py
old-python-build/tests/test_features.py
native/main.cpp:4530–4644
13. Partial files, pause and resume
The two implementations use different storage models.

Python
Python stores individual chunk files:

MyDM temp/
    <task-id>/
        seg_00000.part
        seg_00001.part
        seg_00002.part
        seg_00003.part
The engine retains the mapping between logical segments and existing chunk files.

It also preserves the original chunk location for paused downloads.

Native
Native uses a shared partial file with segment progress stored in SQLite.

This is a valid alternative architecture and does not inherently need replacing.

However, several surrounding behaviors differ.

13.1 Changing the temporary directory
Python preserves the original temporary location for an existing paused job.

Native constructs its partial path using the current application temporary-directory setting:

auto base = temp_dir.empty()
    ? row.path
    : temp_dir + L"\\" + row.filename;
Changing that setting can cause the application to look in a different location when resuming an older download.

The previous partial file may still exist, but the new path may not locate it.

13.2 Changing connection counts
Python has explicit recovery tests covering:

Resuming with a changed thread count.
Repartitioning recovered chunks.
Preserving previously downloaded bytes.
Maintaining segment identities across restart.
Native generally restores its existing segment layout rather than performing the equivalent repartitioning.

13.3 Disk-space checking
Python checks both:

The temporary storage location.
The final destination.
It subtracts existing partial progress where appropriate and includes approximately 5% additional headroom.

Native's initial segmented path checks the final destination folder against the complete expected size.

An equivalent comprehensive check across the temporary and destination volumes was not evident.

This matters when the temporary folder is on another drive.

Severity: High

Source references:

old-python-build/core/downloader.py:505–675
old-python-build/PYTHON_README.md:326–335
native/main.cpp:2573–2576, 4530–4568
14. Checksum and download integrity
Python
Python can accept an expected checksum.

Before publishing the completed file, it:

Verifies that the temporary file exists.
Verifies the expected final size.
Computes the requested checksum.
Compares it with the expected value.
Raises an error if it differs.
Publishes the file only after successful verification.
Native
Native has SHA-256 calculation and checksum-result display infrastructure.

However, its completion calculation is not equivalent to Python's expected-checksum validation pipeline.

There is an important difference between:

Calculated SHA-256:
A17F...
and:

Expected SHA-256: A17F...
Actual SHA-256:   A17F...
Verification:     Passed
Computing a hash does not independently establish that the file is correct.

The native completion flow needs equivalent expected-digest support and a pre-publication mismatch decision where an expected checksum is available.

Severity: High

Source references:

old-python-build/core/downloader.py:1155–1169
native/main.cpp:3798–3830
native/sounds_checksum.h
15. Category routing and destination selection
Python's category system applies earlier and considers more information.

It can use:

Filename.
File extension.
URL.
MIME type.
File size.
User-defined category folders.
Existing category directories.
Explicitly selected destinations.
It also avoids relocating a file unnecessarily when it is already in the correct category directory.

Native discrepancies
Manual Add URL initially resolves output against the main folder.
Automatic browser capture initially selects the configured main download directory.
Response MIME information is not consistently available to native category routing.
Category routing can occur after the initial filename and duplicate decisions.
A prematurely chosen filename can cause an incorrect category.
The File Info category path is more complete than ordinary capture and Add URL paths.
Example
URL: https://example.com/download?id=45
Server filename: Setup.exe
Content-Type: application/octet-stream
Python can resolve the filename during preparation and route it accordingly.

Native may initially classify the URL as a generic download and make destination decisions before the proper filename is established.

Native does support category routing and custom category paths. The issue is that the same routing rules are not applied uniformly at every entry point.

Severity: High

16. Duplicate download handling
Python applies a specific distinction:

File exists in the download list
Show a duplicate dialog, distinguishing:

Same URL and same filename.
Different URL but same filename.
Offer:

Overwrite.
Numbered filename.
Cancel.
File exists only on disk
Automatically choose a numbered filename without presenting the same download-list conflict dialog.

Native status
Native has implemented much of this behavior for manual additions and File Info.

However, automatic captures use a different unique-output workflow.

The native application also has the earlier filename-resolution issue, meaning it may check for a duplicate before knowing the actual server-provided filename.

That can produce inconsistent results depending on how the download was added.

Severity: High

Source references:

old-python-build/app/main.py:2848–2882
native/main.cpp:2081 onward
native/main.cpp:6461–6476
native/main.cpp:7189–7208
17. Progress dialog and download lifecycle
The native progress window has substantial implementation.

It includes:

Filename.
Downloaded size.
Progress.
Transfer rate.
Remaining time.
Segment information.
Connection information.
Normal and minimized display settings.
However, Python has additional lifecycle rules around the window.

Missing or incomplete behavior
Behavior	Native status
Open immediately for a newly requested download	Inconsistent between entry paths
Open while the job is waiting for admission	Different behavior
Honor normal/minimized/none preference	Implemented
Show absolute segment progress	Implemented substantially
Reuse fixed connection slots during dynamic splitting	Limited by engine differences
Close progress on failure and display detailed error	Missing Python-equivalent workflow
Offer address refresh after failed resume	Missing
Show failure only once	Missing equivalent handling
Bring download progress forward after File Info closes	Needs runtime verification
Preserve meaningful error details in the UI	Incomplete
Python manages the relationship between the download, progress dialog, exception message and recovery process more explicitly.

Native's progress UI can display status, but the surrounding recovery behavior is incomplete.

18. Settings that exist but are not fully enforced
This is another significant area.

Several native Options settings are persisted successfully, but their corresponding production behavior is incomplete.

Setting	Python	Native
Default connection count	Applied to new downloads	Not consistently applied to browser captures
Per-host connection count	Applied	Implemented
Global speed limit	Applied	Implemented
Individual speed limit	Applied	Implemented
Download directory	Applied	Implemented
Temporary directory	Applied with existing-job preservation	Existing-job preservation incomplete
Use server file date	Applies server timestamp	Setting saved; equivalent finalization not found
Ignore Last-Modified	Used during resume checks	Setting saved; equivalent engine use not found
Show File Info	Controls prompt visibility	Also affects browser capture enablement
Periodic synchronization	Executed by engine	Settings saved; execution missing
Windows startup	Options updates Windows Run registration	Options persistence present; equivalent immediate registration update not evident
Completion/error sounds	Implemented	Implemented
Manual user agent	Implemented	Implemented
Proxy configuration	Implemented	Implemented with stricter capture restrictions
Site login storage	Protected	Protected
Server file dates
Python performs:

os.utime(self.final_path, (stamp, stamp))
When the corresponding setting is enabled.

Native stores the preference, but I did not find its equivalent in the download finalization path.

Ignore Last-Modified
Python actively consults this setting when deciding whether a resumed download has changed.

Native reads and saves the preference in Options, but the equivalent runtime use is missing from the inspected engine.

This should be addressed carefully while retaining strong content-validation protections.

Severity: High

19. File management and Explorer integration
Python contains several less obvious features that are easy to overlook during migration.

Python behavior
Drag completed files from MyDM into Explorer.
Handle an Explorer move of a completed file.
Adopt the new location rather than attempting to move the file twice.
Rename paused downloads without losing partial data.
Move errored jobs and preserve their new destination for resume.
Retain completed status and actual output location after restart.
Remove list entries while optionally preserving partial data.
Native status
Native includes:

Move/Rename commands.
Opening files and containing folders.
File removal.
Drop-target functionality.
Batch addition.
Partial-file move handling.
History management.
However, I did not find an equivalent complete Explorer drag-out and moved-file adoption workflow.

Dragging items into MyDM is different from dragging completed files out of MyDM and preserving the resulting file association.

The native move and rename paths should also be checked against Python's existing paused and errored job recovery tests.

Severity: Medium

20. Streaming and media downloads
Native has progressed substantially in this area.

Already implemented
HLS master playlists.
HLS media playlists.
Initialization segments.
Byte ranges.
AES-128 HLS handling.
DASH segment lists.
DASH templates and timelines.
DRM rejection.
FFmpeg remuxing.
Stream-size estimation infrastructure.
Browser media discovery.
Missing or different
Python's optional unavailable-fragment continuation behavior.
Python's optional environment-based HLS key and IV overrides.
Consistent transfer of browser-estimated media sizes into native download records.
Consistent display of known versus estimated stream sizes throughout the desktop workflow.
Browser-assisted recovery for streams requiring renewed session information.
Equivalent detailed failure reporting when individual media operations fail.
The updated extension improves the discovery and presentation side, but the native transfer record still needs to consume that information consistently.

Severity: Medium

21. Features that should not be considered missing
I also found several areas where the native implementation is already substantial, despite some of the older parity documentation describing them as unfinished.

These include:

SQLite persistence.
Download history.
Multithreaded range downloading.
Resumable download validation.
Global and individual throttling.
Per-host connection limits.
Named queue management.
Scheduler drag-and-drop.
Queue retry limits.
Download File Info dialog infrastructure.
Duplicate dialog infrastructure.
Category management.
Light and dark themes.
System tray support.
Completion notifications.
Sound settings.
Site login protection.
Grabber projects.
HLS and DASH support.
Native browser messaging.
Persistent capture acknowledgement.
The native application does not need to be rewritten from scratch.

It needs a behavioral parity remediation pass that connects existing infrastructure and restores the missing Python rules.

22. Native improvements that should be preserved
Some differences are intentional improvements over Python.

These should not be removed merely to achieve identical behavior.

Browser and network security
Public-only browser captures.
Private and loopback address protection.
Safe redirect handling.
Restricted header replay.
Certificate validation.
Protection against inappropriate credential forwarding.
Separate handling of manually entered LAN downloads.
Data integrity
Stronger validator checks before retaining partial download data.
Strict HTTP range-response validation.
Protection against unsolicited partial responses.
Durable native acknowledgement before canceling an Edge download.
Application architecture
Native messaging instead of requiring Python's HTTP fallback.
Native Win32 implementation.
Reduced runtime dependencies.
Existing native installer and update architecture.
These are compatible with restoring the missing download behavior.

23. Documentation versus actual implementation
An important finding from this audit is that the existing documentation cannot be used as the sole measure of parity.

There are three different kinds of documentation in the project.

Documentation	Purpose
old-python-build/PYTHON_README.md	Legacy implemented behavior
MyDM_Complete_Guide.md	Architecture, reference implementations and proposed behavior
MyDM_Optimizations_and_Fixes.md	Specific engine improvements and historical fixes
QUEUE_UI_REFINEMENT_PLAN.md	Queue behavior and interface requirements
IDM_SCHEDULER_VIEW_PLAN.md	Scheduler design requirements
native/UI_PARITY_AUDIT.md	Historical native parity assessment
native/UI_PARITY_REMEDIATION_PLAN.md	Native remediation planning
native/PARITY_GATE.md	Release readiness requirements
native/BROWSER_EXTENSION.md	Current browser integration contract
Some proposed functionality was never fully implemented in Python itself.

Examples include features identified in its README as disabled or intentionally unsupported, such as clipboard monitoring controls, certain force/bypass keys, VPN features and localization.

I have not classified those as native regressions.

Conversely, several important Python behaviors are implemented directly in source and tests but are easy to miss when relying solely on the Markdown documentation.

The Python tests are particularly valuable as behavioral specifications.

24. Recommended remediation order
I would divide the restoration into the following milestones.

Milestone 1 — Core download creation and metadata
Priority: Critical

Unified filename resolution.
Unified file size resolution.
Persist known download sizes.
Preserve exact versus estimated sizes.
Resolve metadata before transferring.
Handle starting before preview completes.
Correct stale Add URL previews.
Preserve user-entered filenames.
Correct destination selection.
Unify duplicate checks.
Apply connection settings consistently.
Milestone 2 — Download errors and address recovery
Priority: Critical

Persistent detailed error messages.
Persistent error classifications.
Proper download failure dialogs.
Failed-resume refresh prompt.
Browser-assisted address refresh.
Add URL replacement integration.
Same-page capture matching.
Filename and size matching.
Fresh browser session handling.
Automatic resume after successful refresh.
Appropriate handling of unsuccessful refreshes.
Correct automatic refresh eligibility.
Milestone 3 — Queue and scheduler correctness
Priority: Critical

Correct startup queue execution.
Correct browser capture admission.
Unified job-start mechanism.
Enforce individual queue limits on every entry path.
Detach ordinary completed jobs.
Persistently move exhausted failures to the bottom.
Restore synchronization queues.
Implement periodic remote checks.
Verify manual-stop and startup scheduling interactions.
Milestone 4 — Download engine parity
Priority: High

Live connection-limit detection.
Dynamic segment splitting.
Idle-worker reassignment.
Failed-segment recovery.
Connection-count changes on resume.
Partial-data repartitioning.
Preserve existing temporary file locations.
Destination and temporary storage checks.
Expected checksum verification.
Server file dates.
Milestone 5 — Browser and desktop integration
Priority: High

Launch the desktop application when necessary.
Display the correct download dialog.
Separate capture enablement from File Info visibility.
Correct desktop focus behavior.
Preserve browser-supplied metadata.
Unify automatic and manual capture behavior.
Support the restored refresh workflow.
Milestone 6 — Remaining UI and application behavior
Priority: Medium

Progress window lifecycle.
Completion interaction parity.
Explorer drag-out.
Moved-file adoption.
Remaining Options enforcement.
Media recovery behavior.
Detailed regression testing.
Updated parity documentation.
25. Final assessment
The native build currently has three overarching problems:

1. Multiple download creation paths behave differently
Add URL, browser enqueue, File Info, batch addition and selected-job Resume do not consistently use the same metadata, destination, queue and execution rules.

2. Important Python engine decisions are missing
Especially:

Late filename resolution.
File size propagation.
Error classification.
Intelligent link recovery.
Browser-assisted refresh.
Dynamic segment management.
Synchronization scheduling.
3. Some settings and interfaces exist without complete operational behavior
The clearest examples are:

Periodic synchronization.
Server file dates.
Ignore Last-Modified.
Refresh download address.
Browser capture versus File Info enablement.
My recommendation is to treat the Python implementation as the behavioral specification and the native application as the implementation platform.

The existing Python regression tests should be used to establish feature-by-feature acceptance criteria against the actual native execution paths, rather than only testing standalone C++ helper functions.

Until those behaviors are restored and verified, I would keep the native application in Beta and would not consider it a complete functional replacement for the Python build.