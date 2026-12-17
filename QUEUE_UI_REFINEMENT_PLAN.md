# MyDM pinned-column and Scheduler refinement plan

**Status:** implementation instructions, **not** an assertion that these
behaviors have been implemented. Read alongside `IDM_SCHEDULER_VIEW_PLAN.md`.
Visual reference: `mydm_original_ui_preview.html`. That HTML is a mockup:
use its compact palette, typography, sidebar, toolbar, and three-pane list
proportions, **not** its JavaScript as download/queue behavior.

For browser-download and media-capture follow-up based on XDM's extension and
app source, see `XDM_CAPTURE_COMPARISON_PLAN.md`. Harden the loopback IPC before
expanding the metadata sent through capture.

## 1. Required behavior and interaction contract

### Main download list

- Keep the existing three synchronized panes: File Name/icon **pinned left**,
  configurable columns horizontally scrollable in the middle, and Description
  **pinned against the right edge**. The reference preview shows approximately
  195 px for the left pane and 165 px for the right at its illustrated size;
  treat those as visual guidance, not hard-coded absolute sizes. Retain the
  compact Tahoma/dark styling and queue column shown in the preview.
- A visible vertical grip at the **right edge of File Name** adjusts only File
  Name width. Dragging it right makes File Name wider; dragging left makes it
  narrower. Its left/icon edge remains fixed.
- A visible vertical grip at the **left edge of Description** adjusts only
  Description width. Dragging it left makes Description wider; dragging right
  makes it narrower. Its outer right edge remains fixed.
- Neither grip may resize a different column or move either pinned pane with
  the middle horizontal scrollbar. Other middle columns remain manually
  resizable by their normal heading separators. All widths persist in
  DPI-independent units and restore on next launch.
- Clamp both pinned widths to a readable minimum and reserve a usable minimum
  viewport for the middle pane at the smallest supported window size. If the
  window temporarily becomes too narrow, clamp **displayed** widths only;
  retain user-preferred widths in config and restore them when space returns.

### Queues

- A **new** queue is persisted as **Stopped**. The nondeletable Main queue
  (`Default` internally) is also Stopped in a *fresh* database until explicitly
  started. An existing queue's persisted running/stopped state survives restart;
  upgrading must not unexpectedly pause an in-flight download. A configured
  start-on-startup or valid scheduled start counts as an explicit start.
- "Download Later"/adding to a stopped queue only records membership; it does
  not start network work. "Start now", Start queue toolbar/menu, and the
  explicit "Start Download" action are start operations. Define the latter
  consistently: start the selected job through the queue-limited engine and,
  if needed, explicitly start its queue; do not bypass global/per-queue limits.
  Do not automatically turn a stopped queue on just because it has members.
- A completed job has **no queue membership** and is not listed or counted in
  Scheduler or the sidebar's queue count. On completion, atomically clear
  `queue_id`, `queue_name`, and `queue_position` in SQLite; retain the completed
  download record, output, metadata, and any legitimate `.json` files. Apply
  this to **every download queue**, not just scheduled one-time queues.
  In the All Downloads/Finished views the completed download remains visible.
  On upgrade, detach existing completed queue members idempotently without
  deleting rows or touching disk contents.
- An errored download remains in its queue, displays **Error**, and moves to
  the **bottom** of that queue, behind all pending/paused/active members. Its
  error message and code remain intact, and it must not automatically restart.
  Manual retry/reset changes its status to queued and places it back in a
  defined position (recommended: append after the non-error members). With
  `max_active > 1`, one file error releases its active-file slot so the next
  eligible pending file proceeds.
- Reordering is persistent and controls start order. Drag files **within the
  Scheduler Files tab** to insert above/below another row; retain the existing
  Up/Down controls. Active files have already started, so drag/reorder only
  pending or paused files; error rows remain in a bottom error section and can
  be reordered within that section. Reject an attempted cross-section move
  rather than showing a false order. Do not turn a drag into selection,
  double-click/open, or cross-queue assignment.
- Closing Scheduler—Close button, title-bar X, Escape if bound, or returning
  from `App.scheduler()`—does **not** call `stop_queue`, pause tasks, or change
  `running`. If settings are dirty, Apply only configuration fields and close,
  or ask Apply/Discard/Cancel. Saving a schedule must not itself stop a
  manually running queue; a real stop time or explicit Stop is separate.
  Opening the window, changing tabs/selection, and refreshing its file list
  likewise do not alter queue running state.
- Simplify Scheduler labels: use **Start**, **Stop**, **Start time**, **Stop
  time**, **Date** (for a one-time start), **Days**, **Files at once**, and
  **Files in queue** as appropriate. Remove the literal `YYYY-MM-DD` /
  `YYY-MM-DD` formatting instructions from labels. **Do not remove the date
  requirement** for a one-time scheduled start: offer a separate locale-readable
  date control (e.g. year/month/day spinners or an accessible date picker) and
  a time control. Show and validate the same date/time fields for an optional
  one-time stop. Daily schedules show time and selected weekdays instead.
  Persist epoch timestamps/weekday rules as before; preserve existing schedules
  and per-task scheduled starts on migration.

## 2. Current code paths that must change

| File | Current behavior | Required change |
| --- | --- | --- |
| `app/main.py` around `_build_ui`, `_bind_width_save`, `_save_widths`, `_apply_columns` | Pinned columns are separate Treeviews but resize tracking only observes a Treeview's own heading. Description's **left** boundary has no native separator. | Add explicit pane-boundary grips; bind dragging and save preferred widths without resetting unrelated columns. |
| `core/state.py` `SCHEMA`, `_migrate_queues`, `create_queue`, `assign_jobs`, `reorder_jobs`, `list_queue_jobs` | `queues.running` defaults to 1; legacy migration inserts running rows; reorder can assign arbitrary IDs to a queue. | Default new queues to stopped, migrate existing state safely, add validated transactional ordering and terminal-status membership rules. |
| `core/downloader.py` `_load_queues`, `create_queue`, `add`, `start_queue`, `_start_queued`, `_retire_completed_from_one_time_queues`, `DownloadTask.run` | New queues start running; completion retirement applies only to enabled one-time schedules; error does not change queue order. | Separate explicit start from assignment, detach all completed members, sink errors atomically, keep running state independent of dialog lifetime. |
| `app/dialogs.py` `SchedulerWindow._build_schedule`, `_build_files`, `_move`, `_queue_selected`, `_load_files`, `_apply`, `_close` | Text-entry date-format labels; Up/Down only; reload deletes/reinserts rows; Close calls Apply, which can stop a queue via schedule side effects. | Split date/time controls; implement drop-target drag and stable refresh; isolate settings saves from queue-run transitions. |
| `tests/test_scheduler_queues.py`, `tests/test_gui.py`, `tests/test_engine.py` | Existing tests assume newly created queues can start immediately and one-time-only retirement. | Replace those assumptions and add persisted-order, error-sink, completion, resize-direction, and close-while-running coverage. |

## 3. Implementation sequence

### Phase A — protect data and define the state transition

1. Add tests that fail against today's behavior **before** changing it. Use a
   temporary SQLite DB and temporary output/chunk directories; do not operate
   on the user's live download database or existing IDM process. Back up any
   real MyDM state before a manual upgrade check.
2. In `core/state.py`, make `running=0` the default for *new* queue records
   (both SQL default and `create_queue` API). Change legacy queue inserts
   deliberately, not with a blanket `UPDATE queues SET running=0`:
   - Preserve persisted running state for already established queues, especially
     those containing in-flight tasks.
   - For a database being migrated for the first time, record a schema/meta
     migration marker and initialize queue state according to actual active
     jobs and the user's explicit queue-start history where available.
     Ambiguous old state should not discard or pause active bytes. Newly
     created Main on a genuinely empty DB starts stopped.
   - Keep existing `manual_stopped` semantics and ensure a scheduled start
     cannot override an explicit user Stop without a new explicit Start.
   - Make the migration idempotent and transactional; never remove job rows or
     segment/chunk records as a side effect.
3. Add a store operation such as `finish_queued_job(job_id, queue_id)` which
   updates **membership only** (`queue_id=NULL, queue_name='', queue_position=NULL`)
   after the task is confirmed `completed`. Do it in one transaction with the
   completed status update if feasible. Scope the update by the *expected*
   queue ID so a late worker completion cannot detach a job that the user
   reassigned meanwhile. Decide explicitly whether a reassignment of an active
   job is prohibited (recommended) and enforce that at the API/UI boundary.
4. Add `sink_failed_job(job_id, queue_id)` to assign the errored item the next
   bottom position and compact/reindex members in one transaction. Keep error
   members after non-error members. Detect an actual transition into `error`
   so the same failure is not repeatedly moved on each scheduler tick.
   Handle concurrent completions/failures, restart, and a user drag occurring
   near a state transition under the store/engine locks. Never rewrite
   `status='error'` to queued merely to maintain order.
5. Clean up existing completed membership on startup in an idempotent
   migration or after restore **before** showing queue counts; completed
   records remain in All Downloads. Also prevent completed IDs from being
   passed to `assign_jobs` or `reorder_jobs`. Keep queue names for unassigned
   jobs empty—do not silently restore them to Main.

### Phase B — queue engine and ordering semantics

1. Replace the special-case `_retire_completed_from_one_time_queues` with
   completion retirement for **all** download queues, preferably triggered by
   the completion transition in `DownloadTask.run`/engine callback rather than
   only by the 500 ms scheduler poll. The poll can reconcile missed transitions
   after a crash, but must be idempotent. Do not reuse `DownloadTask.remove()`
   or `_cleanup_partial()`; those can delete files/chunks or DB rows.
2. On an error transition, persist the error first, then move that member to
   the bottom. Keep it visible in the Scheduler as Error; `_start_queued`
   must continue with the next eligible non-error item and respect global and
   per-queue active-file limits. Bounded retries remain deferred unless a
   real retry policy is added and tested; don't display retry controls that do
   nothing. On explicit retry, reset only that task and put it after remaining
   pending items; do not start every other paused task inadvertently.
3. Define one canonical order key per queue: active files already in progress,
   then pending/paused files by `queue_position`, then errors by
   `queue_position`. A queue with multiple simultaneous files follows that
   order for each newly free slot. When changing membership, drag position,
   error position, or completion, renumber to unique contiguous positions for
   current members; keep filename/status/destination unchanged.
4. Tighten `StateStore.reorder_jobs(queue_id, ordered_ids)` and the engine
   wrapper: require the submitted IDs to match the reorderable members in that
   one queue (no duplicates, unknown IDs, completed IDs, active IDs, or IDs
   from another queue). Preserve active/error sections as defined above.
   Under one transaction, update positions; update the corresponding in-memory
   `DownloadTask.queue_position` only after success. On failure, return an
   explicit error and leave both DB and UI order unchanged. Use stable IDs,
   not filenames, to handle duplicate names.
5. `start_queue` changes the persisted running flag and enqueues eligible
   members; `stop_queue` persists stopped and pauses active work safely.
   `create_queue` and assignment never call either. Ensure the explicit
   Start Download entry point uses the engine API without bypassing file-slot
   limits. Saving schedule/limit settings must not call `stop_queue` merely
   because a future start time was entered while the queue is already running;
   a stop action/window is independent.

### Phase C — main-window pinned resize

1. Retain the reference preview's three panes and compact color/typography.
   In `app/main.py`, put a narrow resize grip between `name_tree` and the
   middle Treeview, and another between the middle Treeview and `desc_tree`
   (e.g. `tk.Frame`/`ttk.Separator` with `cursor='sb_h_double_arrow'`).
   Use grid columns `name | grip | middle(weight=1) | grip | description |
   vertical scrollbar`, and put the horizontal scrollbar only under middle.
   The grip must be hit-testable along the header, not just an invisible
   Treeview separator. Do not expose a resize grip at File Name's left edge
   or Description's outer right edge.
2. Record `event.x_root`, the initial displayed width, and the identity of
   the gripped pane on button press. During `<B1-Motion>`, calculate
   `new_name = initial_name + (x_root - press_x_root)` or
   `new_desc = initial_desc - (x_root - press_x_root)`. Clamp to the pane
   minimum and to `available_width - other_pinned_width - middle_minimum`.
   Update the wrapper/grid width **and** matching Treeview column width;
   disable pinned-column `stretch` or otherwise ensure the pane cannot
   independently resize its heading back. Keep the icon gutter fixed.
3. On release, save only the affected preference (`pinned_name_width` or
   `pinned_desc_width`) after a debounce through the existing atomic
   `ConfigStore`. Preserve separate middle-column widths/order/visibility.
   Provide keyboard-accessible width adjustments or the Columns dialog as a
   fallback, with the same directional math and bounds. Avoid storing
   automatic narrow-window clamping as if the user dragged.
4. Confirm row IDs, selection, keyboard focus, vertical scrollbar, hover,
   sorting, and row height stay synchronized while dragging; a grip drag
   must not start row selection or horizontal scrolling. Reapply DPI scale
   without cumulative rounding drift at 100%, 125%, and 150%.

### Phase D — Scheduler window UX and drag-and-drop

1. In `SchedulerWindow`, show explicit Stopped/Running state from SQLite,
   refresh counts and file statuses while open (a Tk `after` timer or
   thread-safe engine event queue), and cancel only that **UI timer** on
   destroy. No queue stop in `_close`, `destroy`, or the caller. Refresh should
   update existing row IDs where possible; do not delete/reinsert the entire
   Treeview on each tick or lose focus/scroll/selection while a user drags.
2. Replace raw one-time start/stop text entries with a **Date** control and
   **Start time / Stop time** controls. Display weekday controls only for a
   recurring rule. Keep accessible labels free of date-format tokens; show
   parsed, localized date values and validate impossible dates, missing time,
   stop before start, and overnight daily windows. On selecting a different
   queue, save/validate only dirty settings; on invalid input keep the old
   selection. Apply should save schedule/limit changes without implicitly
   stopping a running queue. Close should not call `_apply` when nothing is
   dirty; if dirty, Apply/Discard/Cancel is preferable to silent side effects.
3. Bind the Files Treeview's `<ButtonPress-1>`, `<B1-Motion>`, and
   `<ButtonRelease-1>` to a drag state containing source ID(s), original
   order, and starting screen coordinate. Start a drag only after a small
   movement threshold so ordinary clicks and multi-select still work.
   Determine a target row with `identify_row(event.y)` and insertion side
   from the row's `bbox` midpoint; expose a visible insertion line/row
   highlight and optional auto-scroll near the top/bottom edge. Provide
   Escape/cancel to remove the marker without persisting anything.
4. On drop, construct the complete desired order for the movable section
   (preserve the relative order of any multi-selected block), validate that
   the target is the same queue and section, and call the **single**
   engine/store reorder operation. Persist before updating the displayed
   numbering. If validation or DB write fails, restore the original order and
   show a useful error. On a successful drop keep selection/focus/scroll.
   Up/Down uses this same operation; do not maintain two ordering algorithms.
5. Completion removes a row from the Scheduler immediately and decrements
   the queue count. Error updates its status to Error and places it at the
   bottom immediately; the next queued file begins when a slot opens.
   Closing/reopening the Scheduler preserves the queue's running state,
   order, and member statuses. The sidebar and toolbar read the same model.

## 4. Verification checklist and acceptance tests

- **State and migration (`tests/test_scheduler_queues.py`):** fresh Main and
  custom queue are stopped; assigned job stays queued/paused until an explicit
  start; a previously running queue stays running across close/restart; legacy
  active jobs continue rather than being unexpectedly paused; scheduled
  start-on-startup and manual Stop rules still work. Test idempotent upgrade of
  completed rows with output and genuine JSON files present.
- **Completion/error (`tests/test_engine.py` plus queue tests):** complete two
  files under both scheduled and unscheduled queues. Each completion leaves
  its record/file intact but clears membership and updates counts. With a
  controlled failure, verify `error_code`/message preserved, failure at
  bottom, no automatic retry, next item starts and respects limits, then a
  deliberate retry moves only that job into the pending section. Repeat with
  multiple active files and across engine restart.
- **Order persistence:** assign A/B/C, drag C above A, close/reopen the
  Scheduler and restart the engine; verify DB and in-memory order C/A/B and
  actual download start order at limit 1. Test multi-selection, drag-to-end,
  no-op drop, cancel, deletion mid-drag, cross-queue target, active row, error
  section, unknown/duplicate IDs, and DB failure rollback. Verify Up/Down
  uses identical ordering behavior.
- **GUI (`tests/test_gui.py`):** use real Tk geometry: drag the File Name
  boundary +40 px and verify only its **right edge** moves; drag Description's
  left edge -40 px and verify its **right edge remains fixed**. Assert middle
  horizontal scrolling leaves both pinned headings and values visible. Test
  min-width clamping, window shrink/expand, restored preferred widths,
  manual middle-column resizing, selection synchronization and DPI scale.
- **Scheduler GUI:** opening/closing a running queue does not pause downloads,
  overwrite `running`, or stop its schedule; invalid/dirty edits don't change
  running state; status/count/order refresh without destroying the row being
  dragged. Check labels contain no `YYYY-MM-DD` string while one-time date
  scheduling still round-trips.
- **Regression and storage:** run
  `python -m unittest discover -s tests -q`; then manually check 100/125/150%
  display scaling and a real local test server. Preserve category output
  folders under `C:\Users\Muko\Downloads` and chunk storage under
  `E:\MyDM temp\`. Do not expose config, credentials, signed URLs, or new
  queue internals through browser IPC. Do not delete downloads, chunks, or
  genuine `.json` files as part of queue operations.

## 5. Delivery order

1. State migration/defaults and transition tests.
2. Engine completion/error handling and validated atomic order.
3. Pin-boundary grips, width persistence, and narrow-window behavior.
4. Scheduler date/time UI, live refresh, drag-and-drop and close semantics.
5. Full tests, manual DPI/real-download verification, and README update.

Avoid presenting any item above as implemented until its acceptance tests
pass. Periodic synchronization (replace-on-change) and automatic retry
settings remain out of scope unless implemented and tested separately.
