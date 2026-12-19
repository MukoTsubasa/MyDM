# Live-Python → native-preview UI parity: non-theme work plan

> **Status update (18 December 2026):** Retained as historical plan
> evidence. For current packaged Edge/Chromium extension and native-host
> claims (native-only `com.mydm.host`, popup status wording, size kinds,
> manual/bulk durable-ack rules, cold-start sync and extension-only
> staging), [`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md) is
> authoritative; earlier extension statements below are superseded where
> they conflict. Nothing here clears the parity gate or claims a native
> rebuild.

**Status: NOT visually equivalent. Replacement remains blocked.** This is a
source audit, incorporating the reported live-window discrepancies; it is
not a completed screenshot-by-screenshot measurement. The current preview is
`MyDMNative-stageAO-remove.exe` in the approved temporary directory. Stage O added
shared dialog client/button paint and supported Win32 owner-drawn menu
surfaces. Stages P/Q then applied the user's dialog/tab theme guide as
narrow fine-tuning, including the blue selected-tab accent (see below);
these stages did not change menu hierarchy, queue split
controls, list columns, sidebar icons, or obtained side-by-side
Python/native sign-off. Passing tests cover behavior and selected control
properties, **not** rendered parity.
`UI_PARITY_AUDIT.md` contains historical, partly superseded stage-by-stage
claims and line numbers; use this document plus the *live sources* for future
UI work. Do not treat the attached standalone mock as the app to ship.

**Scope of the non-theme plan below:** Preserve the existing theme implementation except for the requested header, DPI, and selection corrections.
Do **not** change palettes, menu/button painting, titlebar colors, dark-mode
APIs, control skins, hover/selection colors, or theme-switch behavior in this
plan. Correct content, hierarchy, geometry, icons, state and actions using
existing surfaces. Theme differences remain documented below as a separate,
unresolved release gate; this scope change does not claim theme parity or
authorize undoing the stage O/P/Q/R/S work. The separate user-supplied stage R
guide explicitly requested the visual fine-tuning recorded below.

### Stage O theme validation (partial, not parity sign-off)

The user-supplied `C:\Users\Muko\Downloads\mydm_win32_c_native_dual_theme_application.cpp`
currently contains a
269-line **fragment**. Its header trailing-area paint and recursive theme
suggestions informed this stage. Its ordinal `uxtheme.dll` exports and
`WM_UAHDRAWMENU*` structures are undocumented and were **not** copied.
Instead, `native_theme_menus.h` uses supported `MFT_OWNERDRAW` menu
measurement/drawing and item-state preservation; `native_theme_controls.h`
uses GDI paint and Win32 control subclassing. The menu data/command handlers
remain the preview's existing ones.

`tests/test_native_theme_controls.py` checks dark/light owner-drawn button
and popup-menu pixels, disabled/check state preservation, keyboard mnemonic
lookup, live menu-bar trailing pixels, toolbar band pixels, and the Add URL
dialog background/button before and after toggling the theme **while open**.
The build's SQLite smoke check and 65 focused native UI/engine/dialog/theme
tests (including all 35 in `tests.test_native`) passed against the separate
stage O executable. These
checks do not cover all Windows versions, popup placement, OS-drawn
checkboxes/combos/tabs/scrollbars, DPI, accessibility, or side-by-side Python
screenshots. Do not mark full theme or UI parity achieved.

### Stage P/Q dialog/tab fine-tuning (partial, not parity sign-off)

Following `C:\Users\Muko\Downloads\mydm_win32_dialogs_tab_control_theme_guide.md`,
`native_theme_controls.h` now strips the visual theme from check/radio/group
buttons so parent `WM_CTLCOLOR*` can color them, strips the Aero theme from
`SysTabControl32`, and subclasses that tab control with flat GDI painting
(dialog `BG` pane, `TOOLBAR_BG` inactive tabs, edge frames, focus only when
the tab has focus). Per the user's correction, the reference Notebook tabs
are treated as blue: the selected tab carries the guide's 2px `BLUE` accent
(dark `#4a9ad6`, light `#2374b8`). The native Scheduler has
no `SysTabControl32` (only Options does), so no Scheduler tab paint was
invented. `main.cpp::apply_theme` now also rethemes already-marked same-process
top-level dialogs, so modal header dialogs follow a live switch.

`tests/test_native_theme_controls.py` additionally checks flat tab pane/tab
pixels and the blue accent pixel in both themes, selected-tab switching,
preserved checkbox/groupbox types and state across toggles, and—against the
separate stage Q executable—the live Options tab pane in light mode and
after toggling back to dark while Options is open. The build smoke check
and the same 65 focused native UI/engine/dialog/theme tests passed against
stage Q. Side-by-side Python
screenshot sign-off, DPI/accessibility checks, and a clean broad-suite rerun
are still outstanding; do not mark theme or UI parity achieved.

### Stage R filename and main-window visual follow-up (partial)

Compared `C:\Users\Muko\Downloads\mydm_win32_visual_filename_mismatch_fixes.md`
with the current `main.cpp` and Python sources. The normal Add URL dialog
already probes HTTP and resolves `Content-Disposition` `filename*` first,
then the final redirected URL, original path, content type and sniffed bytes
through `link_parity::resolve_filename`; it persists the resolved or manually
overridden name and output path before starting the job. New end-to-end
checks verify both `résumé.pdf` from a redirected `filename*` response and
`final-name.zip` from a redirected path (without `Content-Disposition`)
persist to `native_jobs.filename` and the output basename without overrides.
The guide's unconditional `Store::set_filename` during a running download
was **not** copied: renaming paths in flight risks partial bytes, segments,
and checkpoint safety. The `--ui-test` direct-input bypass still uses
`filename_from_url` and is not a substitute for normal-dialog probing.

The top toolbar band and Add URL owner-drawn tile were already colored in
stage O, so no duplicate painting was added. Stage R subclasses the four
main-window `WS_EX_CLIENTEDGE` controls (tree, list, Find, Details) to paint
their outer/inner nonclient frames in the palette rather than OS white/3D.
The tree now uses `TVS_FULLROWSELECT` instead of tree connector lines, clears
system selected/focus drawing in `NM_CUSTOMDRAW`, and restores a focus rect
only for the focused selected row. Live dark/light tests sample the four
frames, a far-right selected-row pixel, and the Add URL tile.

The separate stage R build passed its persistence smoke test and 65 focused
native UI/engine/dialog/theme tests. The tests' existing first-window lookup
was made PID-aware so another open preview cannot mask the test subprocess.
27 parity/link tests also passed. No screenshot-by-screenshot Python/native
comparison or full broad-suite validation was performed; replacement remains
blocked.

### Stage S theme lifecycle follow-up (compile only)

The follow-up `mydm_win32_visual_filename_mismatch_fixes (1).md` refers to a
truncated `main_3.cpp`; mapped its recommendations to the current `main.cpp`.
The tree selection/custom draw, four flat borders, normal-dialog response-name
resolution, and toolbar erasure were already present. Stage S now creates all
visible toolbar tiles as owner-drawn *from the start* (rather than changing
button type after creation), paints the toolbar and client in `WM_PAINT` as
well as `WM_ERASEBKGND`, and removes the system-white main-window class brush.
The parent clips child controls, and the existing y=74 toolbar boundary is
retained rather than copying the guide's older y=60 layout. No in-flight
filename/path mutation was added; see the partial-byte safety note above.
Stage S compiled into a separate preview. As requested, the usual tests
and live pixel checks were **not run** for this stage.

### Stage T/U/V/W/X/Y non-theme parity pass (partial)

Executed plan steps 2–5 plus the user-requested download-header fix, in a
separate preview (`MyDMNative-stageY.exe`):

- **List header (theme):** the header's `NM_CUSTOMDRAW` never reached the
  main window (it is addressed to the ListView parent), so the header kept
  its classic `#f0f0f0` face. `SysHeader32` is now subclassed, owns its
  paint (toolbar surface, edge separators, bold text, hover, sort arrow),
  sets the bold heading font, and live-probes `#303030`/`#e4e4e4` in both
  themes, including after toggling with the window open.
- **Queues (P0):** named start/stop via `Store::apply_manual_queue_state`
  (Stop Qu... no longer calls global stop-all or toggles); body buttons
  resolve Python's `_queue_target` (sidebar queue → selected job →
  Default); independently focusable `▾` picker children on both queue
  tiles with per-queue disabled states; Downloads Start/Stop queue
  cascades with raw names (`Default`, not `Main`).
- **Menus (P1):** File item enablement and Downloads Pause/Stop All are
  refreshed on `WM_INITMENUPOPUP`; Speed Limiter is now Turn on/Turn off/
  Settings…; View gained Hide/Show categories, Arrange files (12 keys +
  Descending), Details and disabled Language; native-only Concurrent
  downloads / Queues / Completion notifications / Columns-submenu items
  removed from the Python-facing hierarchy (handlers/settings kept).
- **Columns (P1):** the 9-column model is replaced by Python's 7 visible
  columns with name-keyed settings and a one-shot versioned translation
  (`column_layout_version=python7_v1`, downgrade-safe); additive
  `started_at`/`last_attempt_at` columns stamped at attempt start;
  Python row values (held size/rate/ETA, percent status, `"%b %d %H:%M"`
  date, stored description), 12-key sorting with reverse-on-descending,
  header drag persists order *and* widths.
- **Sidebar/categories (P1):** Python topology (All Downloads with the
  configured category children; Unfinished, Finished, Grabber projects,
  Queues roots with `Main (n) · Running/Stopped` children and project
  counts); filtering uses persisted `Row.category`/`Row.queue`;
  selecting a queue persists `selected_queue` and clears on category
  views. (Row/sidebar icons followed in stage Z, below.)
- **Find (P1):** no permanent find box in normal mode; Ctrl-F prompts
  (`Find in download list:`) and F3 walks displayed rows, matching
  Python. The `--ui-test` box remains for automation.
- **Dialogs quick batch (P2):** completion popup uses the persisted
  category, `0 B` for zero size, checkmark heading and Python's two-row
  button layout; Add URL shows a Size-only preview label, seeds Threads
  from settings, never disables Add while probing, and submits on Enter;
  Grabber Stop starts disabled; Scheduler status reads
  `Running · N files at once · Scheduled`; Queues buttons are
  Apply limits/Close; Options browse/add captions use `…`.

The build smoke check and the 65 focused native UI/engine/dialog/theme
tests passed against stage Y, plus the python-migration, parity-gate,
UI-parity, link-parity, capture-pinning (40) and category (12) suites.

Stage Z/AA follow-up: sidebar icons are the bundled Python art embedded
as RCDATA at 16/20/24 px (recreated on WM_DPICHANGED), row icons come
from the shell association cache; the status bar now reads Python's
`"{n} download(s) · {active} active · {speed} of {limit} limit ·
Browser capture offline"`; window min/default sizes and body bands
match Python (no search row in normal mode, sidebar/details reflow);
the Duplicate dialog shows only the first match as Name/Size/Source
rows; a modeless Waiting-for-new-data window tracks manual refresh;
removal uses Python's recycle-bin confirmation (checked completed files
go to the Recycle Bin); native-only Options fields are withdrawn from
the Python-facing pages (values still round-trip); Progress tab info
boxes go through a caller callback (the dialogs2 header stays
MessageBox-free by contract, as does Batch's inline error). The full
stage AA run passed 555/556; the WM_APP registry expectation for
WM_REFRESH_DONE was corrected and passed on an isolated rerun.

Stage AB/AC follow-up: the preview no longer starts tray-hidden —
relaunching restores the existing instance, and SW_HIDE/SW_SHOWMINIMIZED
launches are shown normally. DPI scaling is now PerMonitorV2 (manifest +
runtime awareness): logical-constant layout for the main window, toolbar
and header painting, per-DPI font cache, scaled dialog helpers/outer
sizes in ui_dialogs*.h/ui_windows.h and the inline main.cpp dialogs, so
popups/dialogs scale with the monitor like IDM/Python `_px()`. (Two
traps found and fixed: 0x1041 is LVM_SETWORKAREAS, not item-height; and
under PMv2 the ListView recreates its header after first paint, so the
header subclass self-heals on paint/size.) The File Info dialog is
restructured to Python's single Save-As edit with category-driven path
recomputation, remember-caption updates, `+` category creation, folder
hint, and config-keyed queue panel. Scheduler pure helpers landed
(drop-order, epoch parts, queue label/status, name-taken) plus the
completed-row reorder filter. The layout and live actions followed in AD.

Stage AD (delegated implementation + QA fixes): the Scheduler dialog
now has the Python sidebar queue tree, Start now/Stop, Schedule/Files
notebook with Y/M/D spins, dirty tracking with apply-on-switch/close,
file reorder/remove, and callback-based live effects
(buffered intents retained as fallback). Dialog list headers
are themed via a SysHeader32 subclass (same fix as the main header),
the queue picker arrows are drawn triangles, and the Options note is
no longer clipped. The full 556-test suite passed on stage AC; the
focused 65-test bundle passed on stage AD. A seeded 125% run subsequently
found six blue files with zero selected, a single-select list, and actual
client overflow at Options Cancel (9 px) and Scheduler Apply/Close (10 px).

Stages AE–AI: `dialog_layout.h` uses client sizes, accounts for the
nonclient frame at monitor DPI, fits to the work area and rescales from
the original control rectangles when DPI changes. The Options and Scheduler
footers have explicit margins. Spin buttons sit beside the edits; the
Scheduler hint uses wrapping text. File rows use the actual `LVIS_SELECTED`
state, with full-row multiselection. This is independent of the blue
selected-tab accent. The Scheduler now supports section-restricted dragging
and a 700 ms refresh preserving pending edits and file selection by job ID.
The Scheduler and queue store share Python's 0–20 retry range.

The Win32 harness exercises all eight Options pages and both Scheduler
pages with synthetic 96/120/144 DPI transitions, checks light/dark
selection and preserves unsaved input through a refresh. A seeded
125% capture of stage AI shows no client overflow on any Options page
or Scheduler page, no blue rows with zero selected, working
Ctrl/Shift multiselection and spinners, and the Add URL title/control
fit verified in a DPI-aware capture. The isolated Python reference
captures are in `pyref-AD/python-120` under the preview temporary
directory. The clean broad suite passes on stage AI (557 tests).

Stage AJ: the Start/Stop Queue dropdown arrows are separate split-button
segments beside their tiles instead of overlays, so tile hover repaint no
longer erases them. Downloads-list icons now resolve packaged
(MSIX/UWP) associations via `AssocQueryStringW`/`SHLoadIndirectString` PNG
assets before `SHGetFileInfoW` (`.mp4`/`.mp3` previously returned the
generic blank page), fall back to bundled category art instead of a
permanently cached `-1`, strip `.crdownload`/`.part`/`.download` suffixes,
and refresh on rename.

Stage AK: Start/Stop Queue keep independent, borderless dropdown targets
with smaller black arrows. Arrange files and column headers now use the
same click behavior: a different key starts ascending, and repeating the
active key reverses it. Order of Addition compares creation times across
both native and read-only Python history, including fractional seconds.
The legacy reader also takes category and sort fields from the available
Python columns while supporting older databases. Sidebar filters respect
explicit assignments, resolve General rows from the file type and configured
rules, and show Archives under Compressed. Category selection survives
tree rebuilds by name. Filtering the list keeps progress windows open for
hidden downloads.

Stage AK verification: 82 focused tests passed across the native preview,
theme controls, secondary dialogs, category filtering/migration, UI parity
and capture-pinning checks. A seeded 125% run checked both arrow controls
in light and dark themes, menu state for all twelve sort keys in both
directions, persistence after restart, category clicks, chronological
ordering inside Video and an open progress window across a filter change.

Stages AL–AM: reflowed the Scheduler and Options using the 120-DPI
Python captures as the size reference. Scheduler client size fell from
1000×630 to 855×480 px (Python 851×470); Options from 900×545 to
655×405 px (Python 612×371). The remaining Options height accommodates
the inline Site Logins form and validation message. All eight Options
tabs and both Scheduler tabs fit during a live 125% → 100% → 125%
monitor transition; the original size returned. Simulated layout tests
also cover 150%. Add URL and Queues fit at the physical 125% setting.
Captures and geometry are in `qa-stageAD/capture-8ia_mted` under the
preview temporary directory.

Seeded Scheduler checks (`qa-stageAD/smoke-54spw9uo`) confirmed queue
creation and both queue menus after restart, drag ordering and
pending/error separation, completed-row exclusion, a daily schedule
and 18 retries after restart, both deletion choices preserving files
and partials, and stopping one queue while another finished a loopback
transfer. This covers the live lifecycle checks, not full visual
equivalence: the Scheduler controls, file actions/headers and the
Options Site Logins form still differ from Python.

Stage AN: the import CLI now reads older Python databases with missing
optional download columns and reports an unreadable source instead of
silently importing zero rows. Imports continue to use the existing
safe-resume rules. The build uses a fresh scratch database for its
persistence smoke test so successive preview builds are independent.
The CLI dry-run and repeat import passed with both the current and older
Python schemas, with Python inputs unchanged. The full Stage AN suite
passed (561 tests), including the local updater install/rollback harnesses.
A signed production-feed run and browser replacement remain unverified.

Stage AO: download removal uses the same selection rules for the toolbar,
menus and Delete key. A running job stops before its list entry is removed;
the default keeps files and partials. Previous-version entries are hidden
persistently in the preview database, and the Python database and files
remain read-only. The optional Recycle Bin action applies to native files
only. Delete All Completed also hides completed history in the preview.
The full suite passes on this build (562 tests); the focused native bundle
(72) and the Recycle Bin action were also re-checked after the final rebuild.

Stage AP security groundwork (not release-ready): `native_jobs.origin`
records the trusted creation path (manual versus browser-captured) and is
preserved on redownload. Per the user's decision, explicitly entered
LAN/localhost downloads stay supported, while captured or unknown-origin
jobs are public-only. The download helper checks each initial URL's complete
DNS answer set under that policy before opening WinHTTP, and checks redirect
targets before following them. The segment-eligibility probe now disables
automatic redirects and follows only origin-checked, downgrade-rejecting
manual hops with a bounded budget and same-origin header replay. Media
manifests, keys, segments and reloads use the same manual-hop policy. The
direct-only pinned capture transport gained optional pre-body header and
streaming-body callbacks, with isolated large HTTP/HTTPS and refusal tests.
**No actual download, segment reprobe or media fetch uses the pinned stream
yet; all of these connections remain hostname-based WinHTTP.** The
replacement audit therefore keeps `download_dns_pinning` blocked separately
from `ui_parity`. Proxy selection has a pure, URL-bound fail-closed policy
helper but no WinHTTP route adapter; real per-hop pinning and full
download/resume security tests are still required. The latest Stage AP
media-hop preview passed 95 focused tests and the full 578-test suite.
Pre-origin native jobs without a capture ID cannot
distinguish manual from ID-less handoffs and are migrated as manual; review
that ambiguity before any installed switch.

### Stage AP UI P0 queue controls verification (unit)

Plan step 2 was re-audited against `app/main.py` `_tool_button`,
`_queue_dropdown`, `_queue_target`, `start_queue`/`stop_queue` and
`_start_queue_named`/`_stop_queue_named`. The stage Y split-button work is
present in `main.cpp`: the Start Qu... and Stop Qu... tiles each have a
separate `WS_TABSTOP` picker child painted as a small black `▾`, the picker
menu lists every persisted queue as **Main** for `Default` and disables
queues whose running state is incompatible (`!running` for Start, `running`
for Stop), the tile bodies resolve `_queue_target` (sidebar queue, selected
job, then `Default`), and Stop calls the explicit named-queue operation
(`Store::apply_manual_queue_state` plus per-job pause signals), never global
`stop_all` or a toggle.

This unit closed one explicit-target gap: Start/Stop queue menu IDs now
resolve through queue names captured when the toolbar picker or Downloads
submenu is populated, instead of re-reading the sorted queue table at command
time. A queue inserted or removed while a menu is open can therefore no
longer retarget the command to a different queue; synthetic commands with no
open menu still fall back to persisted order for the existing automation.
Owner-drawn painting, colors, hover/pressed/focus and the borderless look are
unchanged.

Automated live-window coverage was added in `tests/test_native.py`: both
split segments are visible, independently focusable (`WS_TABSTOP`),
non-overlapping and right-aligned with equal height; the on-demand picker
menus are read via `MN_GETHMENU` and assert labels plus disabled states; the
Downloads Start/Stop submenus are asserted after `WM_INITMENUPOPUP`; item 0
stays bound to the captured name after a new queue is inserted; body Start
honours the persisted sidebar queue; and a two-queue run with active slow
transfers asserts that stopping (and repeating Stop on) one queue leaves the
other downloading, preserves the stopped queue's partial prefix, and resumes
it to an exact complete file. Result: 5 queue-focused tests passed, all 42
`tests.test_native` tests passed, and the full discovered suite passed 617
tests (0 skipped, 794.8 s) against the isolated preview
`C:\Users\Muko\AppData\Local\Temp\opencode\mydm-ap-queue-parity-20261217-181203-a82ab3\MyDMNative-AP-QueueParity-Preview.exe`
(SHA-256 `1CF91B55BCF3B9572246E61A580C5B89D868DAA1A169E400BDF78C1A7754736A`).
No disabled-state difference remains for the picker; the Downloads submenus
intentionally stay enabled like Python. The picker geometry was not
re-measured at 125/150% DPI in this unit; it uses the existing `px_at`
scaling from stage AB. This is behavioral evidence, not visual parity
sign-off.

Live 150% transitions and complete side-by-side visual sign-off remain
open; passing layout checks does not establish pixel parity.

### Stage AP UI P1 menu data/commands (unit)

Plan step 3 was re-audited against Python `_make_menu` (`app/main.py:1815-1944`),
`_context_menu` (`2321-2393`) and `_queue_context_menu` (`2040-2078`). The six
top-level menus are `Tasks, File, Downloads, View, Help, Registration` in that
order. `native/main.cpp` already carried most of the hierarchy; this unit
closed these data/state gaps without touching `native_theme_menus.h` or any
menu painting/colors:

- Tasks now has Python's separator between **Show drop target** and the
  **Export**/**Import** cascades.
- **Light mode** is re-checked from the current theme on every
  `WM_INITMENUPOPUP`, like Python rebuilding the menu per click.
- File/Downloads enablement is applied to **every** menu position with a
  matching command ID. `EnableMenuItem(MF_BYCOMMAND)` only changed the first
  match, so the duplicate-ID items (**Pause Download** after **Stop
  Download**, and **Stop All** after **Pause All**) previously kept stale
  state.
- Row context: **Refresh download address** is enabled for stopped rows (it
  was inverted), the extra check marks on **On Double click** items were
  removed because Python uses plain commands, and the native-only **Speed
  limit…** command moved out of Python's item list into a final separate
  **Preview** cascade.
- Sidebar context menu added for Python's queue/project nodes: **Start
  queue** (disabled while running), **Stop queue** (disabled while stopped),
  **Open Scheduler…**, **Remove queue…** (disabled for Main/Default) on
  queues, and **Open project…**/**Delete project…** on Grabber projects. The
  clicked node is selected first; commands use the captured node name, not a
  re-read sorted index. Remove queue keeps Python's Yes/No/Cancel choices
  (move to Main, leave paused/unassigned, or keep).
- Tray (**Restore**, separator, **Exit**) and the toolbar queue pickers
  already matched Python and were left unchanged.

`tests/test_native.py::test_python_menu_hierarchy_labels_and_dynamic_state`
now asserts the full label/order/separator/ellipsis inventory for all six
menus and their Export/Import/Speed Limiter/Arrange files/Toolbar/Font
submenus, the disabled Language and registration items, dynamic Light-mode
check state, the checked Arrange radio plus Descending, the named Start/Stop
queue cascades (raw `Default`, always enabled), and File's all-disabled state
with no selection. The harness cannot reliably drive a `TrackPopupMenu` owner
loop for the row/sidebar context menus, so those changes are covered by
source inspection rather than an automated menu dump. The focused native
bundle passed 43 tests and the full discovered suite passed 618 tests (0
skipped, 786.2 s) against the isolated preview
`C:\Users\Muko\AppData\Local\Temp\opencode\mydm-ap-menu-parity-20261217-192559-0f4f82\MyDMNative-AP-MenuParity-Preview.exe`
(SHA-256 `517C23C4BB2E59C95FF0D5DC525979C43825609271B1FC8C83A1FD1CB9EEDDC0`).
DPI re-measurement and side-by-side visual sign-off remain open; this is
behavioral/content evidence, not visual parity.

### Stage AP UI P1 geometry, sidebar and categories (unit)

Plan step 4 was re-audited against `app/main.py` (`_build_ui` 1680-1805,
`_visible` 2624-2635, `_category_names`/`destination_for` and the
`find`/`find_next` pair 3539-3570), `core/categories.py` and
`app/generate_icons.py`. Most of the row was already implemented by stages
Y/AA/AK: the normal-mode URL/search row is absent (Ctrl-F prompts and F3
walks the displayed rows), Details is hidden by default, the sidebar uses
Python's topology (in-panel **Categories**, All Downloads with the
configured/default five children, Unfinished, Finished, Grabber projects,
Queues with `Main (n) · Running/Stopped` children and project counts), the
bundled icon art is embedded, and `show_categories`/`show_details` persist.
This unit closed two remaining behavior gaps and added live coverage:

- Toggling **View > Hide/Show categories** or **Details** only called
  `ShowWindow`; Win32 does not reflow siblings, so the list kept its old
  rectangle until the next resize. Both handlers now re-run the band layout
  immediately (Python's `pack`/`pack_forget` reflow).
- The completion popup still printed the raw stored category. It now uses
  `SidebarCategories::for_row`: an explicit persisted category wins (mapped
  through the Archives alias), and only empty/`General` legacy rows fall back
  to the deterministic extension/rule match. The fallback never writes the
  job, so an extension guess cannot overwrite an explicit category.

`tests/test_native_main_layout.py` (3 live tests) covers: normal-mode bands
(no URL/search row, Details hidden, tree x/width 8/178, list x 194 and body
y 76 logical, in-panel heading row, status at the bottom); the exact sidebar
labels/order/depths including `Images (2)` and `Main (4) · Stopped` /
`Slow (1) · Running`; category semantics (explicit Documents `.mp4` stays in
Documents rather than Video, legacy `General` mp4/mp3 fall back to
Video/Music, the DB category is unchanged) and queue filtering
(Slow=1, Main=4, Queues=5, Finished=1, Unfinished=4, `selected_queue`
persisted); immediate reflow plus restart persistence for both toggles; and
the real Ctrl-F prompt followed by F3 next/wrap. The focused bundle
(`test_native_main_layout`, `test_native_categories`,
`test_native_theme_controls`) passed 8 tests, `tests.test_native` passed 43,
and the full discovered suite passed 621 tests (0 skipped, 530.7 s) against
the isolated preview
`C:\Users\Muko\AppData\Local\Temp\opencode\mydm-ap-layout-sidebar-20261217-200159-fb6132\MyDMNative-AP-LayoutSidebar-Preview.exe`
(SHA-256 `A16993FC54D9FAF0640E542A53C493DA55E9330FFB832BAF37F596A80BE2CFC7`).

Remaining differences (open): `window_rect` persists the outer
window while Python's `window_geometry` is the client geometry, so
min/default sizes only approximately correspond. The original 125% child
measurements came from a DPI-virtualized caller. Stage AS resolves the band
and tile sizes (see below). Side-by-side
visual/DPI sign-off was not obtained, so this is behavioral and structural
evidence only.

### Stage AP UI P1 list model, persistence and row icons (unit)

Plan step 5 was re-audited against Python `COLUMNS`/`HEADINGS`
(`app/main.py:66-75`), `_refresh_once` row values (`2708-2759`),
`_sorted_tasks` (`3603-3623`), `_layout_columns` (`2110-2133`) and
`ColumnsDialog` (`app/dialogs.py:1371-1452`). Stages Y/AK/Z/AJ had already
replaced the nine native columns with Python's seven keyed columns
(name, size, status, eta, rate, date, desc), name-keyed settings, the
Columns dialog, 12 Arrange-files keys, shell/bundled row icons and a
DPI-bound image list. This unit fixed the remaining mismatches:

- **Last Try Date** now prefers the persisted `last_attempt_at`, then
  `started_at`, then `created_at` (previously it never showed the attempt
  stamp even though it was stored and used for sorting).
- Cell text, the header sort arrow and column-width save/apply now use the
  column's **original index**, not its display slot. After a header
  reorder, values, the sort indicator and dragged widths previously went
  to the wrong column.
- The old nine-index settings are still translated (order, hidden
  columns, widths, numeric sort codes), and the original values are now
  also kept under `pre_python7_*` keys so nothing is silently discarded;
  old sort codes 4/6/7 now map to size/added/parent (6 was the old
  URL-comparing "Time left" quirk).
- The icon list is rebuilt from `app->dpi` through `icon_px_for_dpi`
  (deterministic for `WM_DPICHANGED`) and is destroyed with the window,
  clearing the shell-icon cache; row tint, header paint and separators are
  untouched.

`tests/test_native_main_layout.py` gained four live tests: heading names,
default order and DPI-matched widths plus Status/%-date/description values;
a seeded nine-index settings migration (translated order/visibility/
widths/sort, `pre_python7_*` backups, job category/source/description
intact, idempotent restart with the migrated header order); every Arrange
files key and direction persistence; and image-list/row-icon cache
lifecycle. The focused bundle (native, categories, theme controls,
secondary dialogs, main layout) passed 69 tests, and the full discovered
suite passed 625 tests (0 skipped, 534.9 s) against the isolated preview
`C:\Users\Muko\AppData\Local\Temp\opencode\mydm-ap-list-columns-20261217-204305-05cfd6\MyDMNative-AP-ListColumns-Preview.exe`
(SHA-256 `FCE8B9336237D38127F99995414E80986EFB8996C307C56235093CCE1654D4D7`).

Remaining differences (open): no side-by-side visual or DPI re-measurement
was done; the width tests infer the layout DPI from MulDiv rounding, and
the DPI rebuild itself is asserted from the source/helper rather than a
live monitor crossing. Shell association art depends on the test
machine's installed handlers (the bundled fallback is asserted). This is
behavioral/structure evidence, not visual parity sign-off.

### Stage AQ — Options, Scheduler and physical DPI checks

- Options uses the eight Python pages. Native-only controls live in
  Advanced. Site Logins prompts for URL, username and a masked password;
  the owner keeps an index-aligned, DPAPI-protected working list so Cancel
  discards edits and removing/re-adding one identity replaces its secret.
  The dialog receives public URL/user rows only. The Windows proxy button
  reads per-user proxy settings, without writing them.
- Scheduler uses the Python file-action glyphs with tooltips, compares the
  trimmed Files-at-once text to the saved limit, and requires confirmation
  before detaching rows. Completed rows stay excluded from the working list.
- `tests/test_native_stage_aq_dialogs.py` exercises the live tabs, file
  headers, Apply state, Advanced settings, migrated sounds and Site Logins.
  `test_physical_geometry_matches_window_dpi` scopes the test thread to
  per-monitor-v2 while measuring physical rectangles. The earlier
  96-unit readings did not demonstrate a layout bug.
- These checks do not sign off both themes, monitor crossings, live 150%
  layout, all other secondary dialogs or installed-switch behavior.

### Stage AS — measured main-window geometry

- The default window is now computed like Python: 875x465 logical client
  (620x330 minimum), centered on the monitor work area, with Tk's 22-unit
  in-client menu subtracted once and the native menu added as non-client.
- Toolbar band is 60 logical px; tiles are `min(band-6, round(54*scale))`
  centered in it; pickers are 16 logical px; the first tile starts at x=1
  with 2 px gaps, matching `pack(padx=1, pady=3)`.
- Body starts after the band, a 1 px separator and 4 px padding; the sidebar
  is 172 logical px with physical pack margins, the list keeps a 4 px right
  margin, and the Add URL tile has the Python 70 px minimum plus caption
  width.
- A disposable live Python profile at 96 DPI measured menu 22, toolbar 60,
  tile 70x54 at (1,25), picker 16 wide, tree x=6 w=168, list x=180 y=87,
  root client 877x473 (`python-light.png`, `python-dark.png`).
- Nothing was measured at a live 150% monitor: the connected displays are
  120 DPI and 96 DPI. The 120 DPI path is covered by the physical-coordinate
  layout test, not by a visual comparison.
- Final artifact `MyDMNative-StageAS-final.exe` (SHA-256
  `0BA3901F4CF5A76AD9E9AC757239BB5D27C19CB040F72F66B449155CA9805594`)
  passed the full discovered suite: 640 tests, 0 failures, 0 skipped
  (552.6 s). `ui_parity` stays blocking because visual sign-off,
  monitor-crossing checks and the remaining secondary dialogs are not
  complete.

## Source of truth and scope

- Main window, states, labels, menus, toolbar, filtering, row text and dialogs:
  `app/main.py` (notably `COLUMNS`/`HEADINGS` 66–75, `TOOLBAR_ACTIONS` 76–90,
  `_style` 1363–1483, `_build_ui` 1680–1805, `_make_menu` 1815–1944,
  `_visible` 2624–2635 and `_refresh_once` 2679–2842).
- Popup layouts/labels: `app/dialogs.py`; titlebar/palette: `app/window.py`,
  `app/theme.py`; category/file icon assets: `app/generate_icons.py`,
  `app/icons/`, `app/windows_icons.py`; download category semantics:
  `core/categories.py`. The preview lives in `native/main.cpp`,
  `native/toolbar_icons_gdi.h`, `native/ui_dialogs.h`,
  `native/ui_windows.h`, and `native/ui_dialogs2.h`.
- Preserve real native downloads, partial-file validator/size/flush safety,
  installed Beta/extension/installer/read-only Python jobs, and preview-only
  output path. UI work must not silently change how jobs are resumed or
  migrated.

## Confirmed main-window discrepancies

| Surface | Live Python | Current native preview | Impact / correction |
|---|---|---|---|
| Theme surfaces (deferred after stage Y) | Python palette and ttk surfaces (`app/theme.py`, `main.py:1363–1483`) | Stages O–Y improve menus, toolbar, dialogs, Options tabs, main-window borders, selected tree row and the download-list header but have not established full rendered parity; some OS-drawn controls still differ. | **Out of scope for the non-theme plan.** Freeze stage Y theme code; do not infer visual sign-off from non-theme tests. |
| Queue toolbar | Main action and independently focusable `16px` `▾` picker in each of Start Qu… / Stop Qu… tiles; popup lists each queue, displays Default as **Main**, and disables incompatible states (`main.py:1528–1533,1606–1638`) | One owner-drawn button each, **no picker**. The toolbar commands use `queue_running`/global `stop_all`; the existing named-queue menu ID range **toggles** queue state (`main.cpp:9671–9685,10104–10116`). | Add real split-button hit regions/child controls and named-queue menus. Do not wire Stop Qu… to global Stop All or a toggle; keep other queues/downloads intact. |
| Top-level and popup menus | Six top triggers with dynamic commands/states; Python submenu hierarchy and context/tray actions (`main.py:1681–1693,1815–1944`) | Stage O paints the existing Win32 menu surfaces, but the command hierarchy, text and state still differ (`native_theme_menus.h`, `main.cpp`). | Match labels, order, separators, shortcuts, enabled/checked state, submenu contents and keyboard actions. Preserve the stage O menu painting; **do not** change menu skin, colors or popup rendering in this scope. |
| Menu content | Downloads has **Start queue** and **Stop queue** submenus with named queues; **Speed Limiter → Settings…**; View has **Hide/Show categories**, **Arrange files** (12 keys + Descending), **Details**, Font, Toolbar, Categories, Columns, disabled Language (`main.py:1862–1943`) | Downloads Start/Stop are single commands; Speed Limiter has extra global/job/host prompts and no Settings; View has extra Columns submenu for native-only columns and lacks Hide/Show, Arrange files, Details, Language. Native-only Concurrent downloads/Queues/notifications/Progress items alter order (`main.cpp:8989–9075`). | Build exact label/order/shortcut/ellipsis/checked/disabled inventory. Retain useful native-only operations behind appropriate existing UI or a clearly separate preview/debug path, not interspersed with the Python menu hierarchy. Do not assume identical wording implies identical action. |
| Window geometry | Default up to ~875×465 logical px, min 620×330; menu 22, toolbar 60, one-pixel separator, left sidebar ~172, list fills remaining area; details **hidden by default**, status bar at bottom (`main.py:1151–1174,1681–1805`) | Default 920×560, min track 850×450, an extra Find/edit row at y≈78, list/tree start y=116, read-only details EDIT always visible (`main.cpp:9109–9298,9320–9355,10790`). | Match band sizes and DPI-scaled positions without repainting them. Move search into Find action; remove the always-visible URL bar in normal mode; implement optional Details controls using existing colors. Test narrow/wide and monitor changes. |
| Download table schema | Icon and file name in `#0`, followed by **Size, Status, Time left, Transfer rate, Last Try Date, Description**; hidden id/name data, description last and stretchable; status shows percentage while active; dates `"%b %d %H:%M"` (`main.py:66–75,1744–1762,2110–2133,2735–2759`) | Nine visible columns: File Name, Size, Status, **Progress, Downloaded, Transfer rate, Time left, Source, Category**; order/visibility persisted as nine numeric indexes (`main.cpp:2116–2121,2324–2372,8415–8472,9274–9290`). | This is a **data-model + settings migration**, not a heading rename. Use Python's keys/order/widths, show stored `row.description`, persist/display last-attempt timestamp (Python falls back to started/created), put percentage in Status; retire native-only columns from the matching view without losing data. Remap old native indexes safely and test restart. |
| Row content/icons | Python rows have file-association/executable icons beside the filename (`main.py:1485–1519,2142–2163,2754–2759`) | Native ListView uses text only (`LVIF_TEXT|LVIF_PARAM`, `main.cpp:2332–2337`), without an image list. | Attach a DPI-aware image list and shell/fallback icons, cache and release resources, and reserve icon/text width. Leave row tint, separators, selection and header paint untouched. |
| Sidebar labels/tree/icons | Heading **Categories** *inside the left panel*; root **All Downloads** with **Compressed, Documents, Music, Programs, Video**; separate Unfinished, Finished, Grabber projects, Queues; queue children `Main (n) · Running/Stopped` (`main.py:1706–1739,1960–2028`) | Standalone Categories label above sidebar; root/siblings differ: **File types** group, **Media**, **Other**; category tree built without `TVIF_IMAGE`; grabber children lack counts; **no Queues node** (`main.cpp:1985–2019,9187–9211,7435–7477`). | Rebuild topology/order/labels and image list using `app/icons`/`generate_icons.py`; add queue children and project counts/context menus. Hide/show whole sidebar and persist setting. Python's sidebar defaults omit Images even though routing/File Info supports Images—do **not** invent an Images sidebar node without checking the chosen live config. |
| Category meaning | `_visible` uses persisted `task["category"]`; custom categories are supported; Unfinished excludes completed; selecting queue filters jobs by queue (`main.py:1191–1226,2624–2635`; `core/categories.py`) | `file_view(filename)` merges audio/video into Media and sends other formats to Other. `visible_in` filters by that derived type; list, sorting and completion popup recompute category even though `Row.category` is persisted (`main.cpp:1999–2019,2274–2299,2369,2944–2947`). | Use `Row.category` consistently for sidebar filter, row/notification text and sorting; keep routing rules and manual category selection separate. Define deterministic fallback for legacy rows; never overwrite explicit category from an extension guess. |
| Status/find/sort | Bottom text is total downloads, active, speed/limit, capture-ready/offline; Ctrl-F opens Find, F3 walks matches, Arrange files has 12 named sort keys (`main.py:2834–2840,3539–3570,3603–3623`) | Bottom shows selected view/queue/global flags and "Preview only"; always-visible search filters filename/URL/status; nine numeric list-column sort keys (`main.cpp:2025–2031,2277–2302,2377–2388,9173–9186,10274–10290`). | Restore Python's interaction and display. Keep truthful preview identity outside the matching in-app status (e.g., separate executable/window identification); do not falsely advertise browser capture ready. Add missing sort keys and state mapping; avoid treating the live Find behavior as a filter box. |
| Toolbar icons/sizing | Python glyph subjects, captions, order, 70×54 tile at 100%, picker width and DPI-scaled hit regions (`main.py:1521–1619,3728–3746`; `app/pillow_icons.py`) | GDI+ glyphs adapted from the supplied sample, forcibly shrunk widths and no queue picker (`main.cpp:2691–2775,8479–8545`). | Match glyph *content*, captions, sizing and hit targets against Python, not the sample. Do not change icon ink, tile background, hover/pressed/focus painting or the stage O renderer. |

The live Python UI also has a category-startup edge case: `_build_ui`
inserts the five default sidebar categories, while `_rebuild_categories`
is called after an edit but not on initial startup (`main.py:1717–1739,
3679–3721`). Capture both an untouched default config and a customized
config in the baseline; decide explicitly whether to reproduce that
reload behavior or fix it in Python first. Do not invent categories
merely from the standalone C++ example.

## Secondary UI and behavior inventory

Stage O's shared dialog theme is **frozen for this scope**. The following
inventory is about field text, layout, control presence/state and commands,
not recoloring dialogs. Existing OS-drawn tabs, combo dropdowns,
checkbox/radio indicators, scrollbars and borders are a separate theme gap.
Treat each window as a separate interaction/geometry row:

| Python source | Native counterpart | Specific review/action |
|---|---|---|
| `main.py:195–329` Add URL | `main.cpp` Add URL proc | Compare field grid, queue choice, preview/size, validation, button text/order, default focus and keyboard action. Do not change button paint or titlebar. |
| `main.py:332–515` File Info and `518–553` Duplicate | `ui_dialogs.h` | Match optional queue panel, category/path/size placement, text/buttons and capture foreground rules. Preserve capture ack and duplicate safety; leave control skin unchanged. |
| `main.py:556–657` Properties, `659–675` Waiting, `678–767` Completion, `770–1013` Progress | `ui_dialogs2.h`, `main.cpp` | Exact captions/layout/read-only fields, the link, progress controls, row icons and notification checkmark; native completion currently recomputes category and places Don't show again in the main button row, unlike Python. Match real status/window resize and non-activating completion behavior without recoloring controls. |
| `dialogs.py:72–410` Options (8 tabs) | `ui_windows.h` | Tab contents/labels/ordering and page dimensions; native adds fields absent from Python (e.g. maximum simultaneous downloads, per-job speed, raw categories JSON). Keep native settings available without changing Python-facing form; compare secondary credential prompts without skin changes. |
| `dialogs.py:415–479` Batch, `482–625` Queues, `628–1368` Scheduler | `ui_dialogs2.h`, `ui_windows.h` | Check exact headings, queue tree/sidebar versus combo, schedule/files tab placement and controls; native scheduler currently uses a queue combo, plain Start/Stop and one page, not Python's sidebar tree + notebook + Apply/Close. Preserve reorder/limit semantics. |
| `dialogs.py:1371–1452` Columns, `1455–1514` Toolbar, `1517–1550` Font, `1553–1583` Category, `1586–1800` Grabber, `1803+` Drop target | `ui_dialogs2.h`, `main.cpp` | Rebuild columns on the corrected schema, align labels/size/order and category actions; verify DPI/clipping. Native font fallback is an edit dialog rather than Python's font-family combo/spinbox. Compare Grabber's Use/File/Type/Category/Found on headings and project controls. |
| Tk dialogs, native file pickers, error/confirm boxes, tray | Python `tk.messagebox`/filedialog and `app/tray.py`; native `MessageBoxW`, common dialogs, `TrackPopupMenu` | Inventory exact wording, command state and behavior. Leave system-dialog chrome, tray/context-menu painting and titlebars unchanged. |

Also compare help text and preview-only labels, tooltip/disabled states,
row/context-menu command ordering, selection/multi-selection, queue
running/stopped **text**, and icon placement at 100/125/150% DPI. Keep
existing colors, scrollbar/tab/header styles and theme transitions
unchanged. Run both current themes as a regression check, not a styling task.

### Cross-cutting workflows to re-audit alongside appearance

The native preview already has implementations and tests for much of the
engine, but a matching-looking control is not proof of matching behavior.
For every screen above, trace the Python command into the native command
handler and persisted state: Add URL and browser-capture File Info
(prompt/duplicate/download-later), batch/import/export/drag-drop, resume/
pause/stop/cancel and verified partial-file reuse, named queue schedule/
reorder/remove, category rules versus explicit choice, completion and
notification suppression, file move/rename/recycle/remove, refresh-link
confirmation, sounds/checksum, login protection and proxy, grabber projects,
update offer/skip/rollback, tray/minimize, font/column/toolbar/geometry
restart persistence. Run against disposable jobs and a fixture server;
never make a UI screenshot test depend on public downloads. Specifically
confirm the native queue Stop action, currently wired to global `stop_all`,
does not lose jobs or bytes when changed. Audit release-blocking network
DNS pinning and signed-update validation separately from UI parity; a
UI fixes cannot clear those gates.

## Execution order and acceptance gates

1. **Freeze a non-theme reference matrix and safe fixture.** In isolated
   config and native DB, create queued/downloading/paused/completed/errors,
   explicitly assigned/custom categories, two named queues in different
   states, a grabber project and long filenames. Record Python's labels,
   hierarchy, control existence/order, geometry, icon subject/placement,
   enabled states and keyboard behavior for the main window, every menu and
   dialog at default/minimum size and 100/125/150% DPI. Use both existing
   themes only to detect regressions; do not make pixel/color targets part
   of this scope. Never write to installed Beta or Python jobs.
2. **Correct queue controls and state (P0).** Provide two
   independently focusable split actions with right-side `▾`, dynamically
   populated named-queue popup and disabled states. Normal body click must
   target the Python `_queue_target` (selected sidebar queue, then job, then
   Default). Route start/stop to explicit named queue operations, never
   global `stop_all` or toggle-on-repeat. Test two queues + active transfer:
   stopping one must not stop the other or corrupt partial bytes. Reuse
   existing button/menu painter and colors.
3. **Match menu data and commands (P1).** Map all six top menus and
   submenus, row/sidebar/tray contexts and the queue pickers to Python's
   exact labels, order, ellipses, shortcut text, check/radio/disabled state
   and actions. Populate on open from current selection/queue settings.
   Preserve Alt/arrow/Esc and screen-reader navigation. Put preview-only
   commands in a separate path. Do **not** replace `native_theme_menus.h`,
   change popup colors, or rebuild the menu bar for appearance.
4. **Rebuild main geometry, sidebar and categories (P1).** Match window
   minimum/default sizes, menu/toolbar/body/status band *positions*,
   optional Details, and Python Find rather than the permanent search bar.
   Build the Python sidebar topology, queue/project nodes and context
   actions, use persisted `Row.category`, and add icon image lists.
   Verify empty/custom/legacy categories and renamed queues. Preserve
   existing backgrounds, borders, selection colors and titlebar.
5. **Migrate list model and persistence (P1).** Replace nine numeric visible
   columns with Python's seven visible keys/order, status percent and date/
   description display; define a last-attempt timestamp persistence policy
   (fall back to created/started like Python); map existing native column
   width/visibility/order/sort preferences without data loss. Update Columns
   and Arrange files together. Add row file icons without recoloring rows.
   Test a new DB and an existing stage N/O DB.
6. **Close non-theme secondary-window gaps (P2).** Work through the
   inventory above: captions, field labels/placement, tab/page order,
   editable/readonly state, default focus, buttons, interactions and
   dimensions for each dialog, progress, completion, Find, Help, notification
   and tray. Leave all current paints and OS chrome unchanged.
7. **Verify non-theme parity and regressions.** Add automated
   assertions for menu hierarchy/disabled state, split-button hit regions
   and command target, tree/image-list items, visible column names/order,
   row/category/date/status values, dialog control enumeration, DPI
   geometry, action results and persistence. Run existing tests against a
   separate preview, repeat representative workflows in both current themes
   and after restarts, and review side-by-side *layout and content* screenshots.
   Assert that existing theme outputs did not change, but do not redesign
   them. Record remaining differences with severity and sign-off evidence.

**Scope acceptance:** no outstanding P0/P1 *non-theme* content, layout or
interaction difference in the approved checklist; safe migration,
preserved download correctness, full tests and live-window non-theme
comparisons pass. **This is not a replacement gate:** outstanding theme
parity still needs separate user-approved verification/work, and signed-feed
updater/rollback plus download-path DNS pinning remain separate blockers.
Installed files stay unchanged until the user explicitly authorizes
replacement.
