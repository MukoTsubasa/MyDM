# IDM Scheduler, Queues, View, and persistent layout: implementation plan

**Follow-up:** See `QUEUE_UI_REFINEMENT_PLAN.md` for the requested stopped-by-default
queues, completion/error ordering, Scheduler drag-and-drop and labels, and
directional pinned-column resizing based on `mydm_original_ui_preview.html`.
That newer plan supersedes conflicting behavior below.

This is an implementation plan, not a claim that the features below are already
working. The immediate File-menu exception was separately fixed in
`app/main.py` and covered by a regression test.

## Reference behavior observed

- Live IDM 6.43, **Downloads → Scheduler**: left queue tree (Main download
  queue, Synchronization queue, additional queues, Download limits), New queue
  and Delete buttons; **Schedule** and **Files in the queue** tabs for the
  selected queue; Start now, Stop, Apply, Close. New queue prompts for a name.
- Schedule tab: one-time download / periodic synchronization, optional start
  on application startup, start once or on selected days, independent stop
  time, retry limit, optional completion actions. Files tab: ordered jobs,
  move/reorder controls, and **number of files at the same time**, not the
  number of HTTP connections per file.
- Live View menu: show/hide categories; Arrange files (addition order, file
  name, size, status, time left, rate, last try, description, save path,
  referer, parent page); toolbar customization/size/style; Customize URL List
  (show/hide, order, width, reset); font and language. The URL-list dialog
  includes a **Q** queue indicator.
- IDM documents per-queue filtering in the sidebar, assigning jobs by
  right-click or drag/drop, per-queue start/stop, and reordering in Scheduler.
  IDM removes completed downloads from one-time download queues without
  deleting the download record. The user additionally wants **File Name
  pinned left and Description pinned right**; this is a MyDM layout requirement,
  not a claim that IDM pins Description.
- Sources:
  https://www.internetdownloadmanager.com/support/idm-scheduler/idm_queues.html
  https://www.internetdownloadmanager.com/support/idm-scheduler/idm_scheduler.html
  https://www.internetdownloadmanager.com/support/using_idm/using_idm.html

## Current gaps and incorrect affordances

- `core/downloader.py`: `queues` is only a name→limit dictionary. `queued`
  tasks start automatically after their per-task start time. No persisted
  queue-running flag, queue order, recurring start/stop window, or global
  concurrency enforcement across simultaneously running queues. Calling
  `task.resume()` on every paused item bypasses the queue's limit.
- `app/dialogs.py`: QueueDialog can edit names/limits but does not list or
  reorder files. SchedulerDialog schedules **one task**, not a queue. Its
  QueueDialog label "Connections" is inaccurate: the limit counts files.
- `app/main.py`: selecting "Queues" shows every download instead of a queue
  tree/filter. Context-menu "Add to queue" changes only one selection;
  "Delete from queue" is disabled; a deleted queue can leave jobs assigned to
  a nonexistent name. Queue start/stop duplicates logic in several places.
- `app/main.py`: View → Toolbar → Customize opens the **columns** dialog;
  sort_ascending is unused; sorting by the last three IDM fields is absent.
  Column dialog loses the order of hidden columns, and manually dragged
  widths are never written to config. All columns have `stretch=False`, so
  Description neither fills the right edge nor stays visible when scrolled.
- `%APPDATA%\MyDM\config.json` already exists, but `save_config()` silently
  swallows failures, rewrites in place, and does not capture all UI changes.
  Jobs, queue names, and per-job scheduled times currently live in SQLite.

## Implementation sequence

### 1. Persistence and migration (before replacing dialogs)

1. Keep `%APPDATA%\MyDM\config.json` for user preferences: general Options,
   `show_categories`, toolbar size/visible button order, sort key/direction,
   pinned Description width, middle-column order/visibility/widths in
   DPI-independent units, last window geometry, and selected queue. Preserve
   the existing DPAPI-encrypted site-login format; never export private config
   through browser IPC.
2. Replace free functions `load_config`/`save_config` with a validated
   `ConfigStore`: schema version, defaults/deep merge, range checks, backup or
   recovery on malformed JSON, temp file + flush + `os.replace` atomic save,
   serialized/debounced writes, and visible error reporting when a save fails.
   Do not overwrite an unreadable config with defaults without warning.
3. Make SQLite the **single source of truth** for queue definitions and job
   membership. Add `queues(id PRIMARY KEY, name UNIQUE, kind, position,
   max_active, enabled, running, schedule_json, created_at, updated_at)` and
   `downloads.queue_id`, `downloads.queue_position`, `last_attempt_at`; retain
   existing `queue_name` during migration until all consumers are converted.
   Existing `config["queues"]` names/limits and `downloads.queue_name` must
   migrate to stable IDs; unknown job queue names become real queues, not
   silently "Default". Migration must be transactional and idempotent.
4. Create nondeletable Main download queue; create Synchronization only if its
   behavior is implemented (otherwise do not offer a fake one). Default new
   items to Main. Never remove download records/files when deleting a queue.

### 2. Queue engine and actual scheduling

1. Separate **membership**, **queue running state**, and **download status**.
   Provide engine operations `create_queue`, `rename_queue`, `delete_queue`,
   `assign_jobs(ids, queue_id)`, `remove_jobs_from_queue(ids)`,
   `reorder_jobs(queue_id, ids)`, `start_queue`, `stop_queue`, and
   `update_queue_schedule`. They validate state and persist before returning.
2. Queue deletion prompts to move all members to Main or leave them paused and
   unassigned; never delete the download or partial chunks. Prohibit deleting
   Main. A rename changes the queue record, not every job row.
3. Scheduler loop starts at most `min(queue.max_active, available_global_slots)`
   **files** in saved queue order. Maintain separate per-file segment-thread
   limits from Options → Connection. Avoid starting a manually stopped queue
   and avoid direct resume of all queue members. Failed jobs should retry with
   bounded/backoff policy only if configured, then advance to the next item.
4. Define schedule as a **per-queue** rule: disabled / once at / selected
   weekdays at local time; optional independent stop time (including
   overnight crossing), retry count, start on startup. Persist next-fire and
   relevant running state; prevent duplicate firing on restart or daylight
   saving transitions. Stop pauses active jobs but retains partial chunks and
   queued membership; schedule end does not mark every job canceled.
   Reconcile existing per-task `scheduled_start/end` without silently
   discarding them (migrate or keep explicit per-job gating).
5. When a one-time queue finishes an item, remove **membership** while
   retaining its completed row and file. Treat synchronization as a separate
   later batch: compare validators, safely replace changed output, keep
   membership, and add dedicated tests before exposing it. Defer dial-up,
   forced shutdown, arbitrary post-run program execution, and quota controls
   unless explicitly requested; disable/defer rather than simulate them.

### 3. IDM-inspired Scheduler and queue assignment UI

1. Replace the per-file SchedulerDialog and small QueueDialog with one
   `SchedulerWindow` in `app/dialogs.py`: queue tree and New/Rename/Delete;
   Schedule and Files tabs; Start now/Stop/Apply/Close. Files tab shows order,
   status and the per-queue simultaneous-files spinner; Up/Down, remove from
   queue, and move selected jobs to another queue. Changes to order/membership
   persist immediately; schedule/settings save on Apply/Close with validation.
2. `app/main.py`: expand sidebar `Queues` into actual named children with
   counts and running/scheduled indicators. Selecting a child filters by
   `queue_id`; right-click queue offers Start/Stop/Edit/Rename/Delete.
   Downloads menu and toolbar draw queue names/states from the same model.
3. Add **Add to queue → [name]**, **Move to queue → [name]**, and **Remove from
   queue** to the selected-download context menu, operating on all selected
   eligible rows. Show queue choice on Add URL/File Info/batch dialogs. Disabled
   states must reflect completed/running eligibility and queue kind; queue
   commands cannot silently trigger immediate downloads.
4. Add a Q indicator (or accessible text queue column) to the main list.
   Preserve current selection, scroll position, active progress and ordering
   while queue membership changes. Keep UI callbacks on Tk's main thread.

### 4. View menu and pinned Description

1. Match applicable IDM View operations: category toggle, sort by every field
   with real backing values, header-click ascending/descending, URL-list
   columns dialog (visible/order/width/reset), and separate toolbar button
   customization. Do not route toolbar customization to column customization.
   Disable unavailable tray styles/new toolbar downloads/languages instead of
   pretending they work. Last Try Date needs persisted `last_attempt_at`.
2. Keep File Name fixed on the **left** and Description fixed at the **right
   edge**; only the middle columns scroll horizontally. A robust Tk option is
   three synchronized Treeviews sharing item IDs: left icon/name, center
   user-resizable columns, right Description. Synchronize vertical scroll,
   selection, hover/keyboard navigation, sorting, filtering and row heights;
   allow drag resize of the two pinned widths but never let center's horizontal
   scrollbar move them. Set minimum widths and behavior for narrow windows.
   If this is too costly, first prototype and test the alternative of a
   stretchable final column; **do not call that "pinned"** because it disappears
   when the middle columns overflow.
3. Keep column order for hidden columns and update only columns explicitly
   edited by the user. Detect `ttk.Treeview` header separator drag on
   ButtonRelease; save actual widths (divide by current DPI scale) after a
   debounce. Do not overwrite manual widths on refresh or monitor DPI changes.
   Reload layout on startup and verify widths at 100/125/150% DPI.

### 5. Validation and delivery

- Unit/state tests: migration from existing config+SQLite; queue
  create/rename/delete with members; stable IDs; ordering; two queues
  respecting per-queue and global limits; manual stop; retry; future/recurring
  schedule across restart and midnight; no accidental resume/delete.
- GUI tests: each File/Downloads/View menu opens for no selection and each job
  status; multi-select assignment; queue sidebar filtering; Scheduler
  Apply/Close and invalid input; header sort direction; hidden-column
  retention; toolbar dialog distinct from columns dialog; pinned Description
  visible during horizontal scrolling and resize; width and window settings
  restored after restart.
- Integration: local test HTTP downloads with independent queues, pause/stop
  and resume; no `.json` sidecars, chunks stay under `E:\MyDM temp\`, completed
  files stay in `C:\Users\Muko\Downloads\<category>\`; no changes to existing
  IDM tasks. Run `python -m unittest discover -s tests -q` plus manual
  100/125/150% DPI checks. Document supported versus deferred features.
