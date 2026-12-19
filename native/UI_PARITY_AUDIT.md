# UI parity audit — live Python UI vs native preview

> **Status update (18 December 2026):** Retained as a historical log. For
> current packaged Edge/Chromium extension and native-host claims
> (native-only `com.mydm.host`, popup status wording, size kinds,
> manual/bulk durable-ack rules, cold-start sync and extension-only
> staging), [`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md) is
> authoritative; earlier popup/desktop-window/HTTP-link statements below
> are superseded where they conflict. Nothing here clears the parity gate
> or claims a native rebuild.

> **Historical log, not the current parity verdict.** Several early tables
> below predate stages K–N and some "implemented" entries only assert
> structural similarity. See `UI_PARITY_REMEDIATION_PLAN.md` for the current
> source-based discrepancy inventory and acceptance plan. UI parity is
> **not achieved**, despite 554 passing stageN tests.

Scope and method: live code wins. Python sources are `app/main.py` (main
window, menus, toolbar, sidebar, most dialogs) and `app/dialogs.py` (Options,
Batch, Queues, Scheduler, Columns, Toolbar, Font, Category, Grabber, Drop
Target), plus `app/tray.py` and `app/capture.py` where noted. Native sources
are `native/main.cpp` only for UI (menus, toolbar, dialogs, prompts, tray).
This audit deliberately does **not** touch the installed Beta, the extension,
the installer, or the native host registration. Historical guide/README text
is corroboration only (native/README.md:78-80, 103-104, 158-164 already say UI
parity and update/rollback are unverified) — every row below was checked
against live code. Pixel/icon matching is out of scope; user-visible menus,
dialogs, actions and settings are in scope.

Priority key: **P0** = core capture/queue/settings flows a user hits daily;
**P1** = common dialogs/actions; **P2** = minor/cosmetic/help text.

## Implemented in native (parity, with the differences that remain minor)

| Area | Python (live) | Native | Notes |
|---|---|---|---|
| Main window shell: menu bar, toolbar row, category sidebar, task list, details pane, status bar | `app/main.py:1680-1805` | menus+toolbar `native/main.cpp:4837-4948`, sidebar `4972-4996`, list `5004-5057`, details `5059-5062`, status `5063-5065` | Same overall layout. Sidebar/list *contents* differ (see partial table). Window title differs by design: `native/main.cpp:5854` "MyDM Native Preview — 1.0.2 Beta (experimental)" vs Python `app/main.py:1155`. |
| Add URL dialog (URL, editable name, async probe, source page, threads 1–32, queue, speed) | `app/main.py:195-329` | `native/main.cpp:3396-3651` (`add_link_proc` 3509, `submit_link` 3445) | Probe shows type+size (`3592-3595`). Missing "Download Later" (P0 below) — native always starts. |
| Download Now / Pause / Stop all / Delete selected / Delete completed / Open file / Open folder | menus `app/main.py:1852-1861,1863-1867`; toolbar actions `76-90`, commands `1659-1666` | menus `native/main.cpp:4845-4853`; toolbar `4919-4939`; handlers `5382-5463` | Core actions exist. Remove semantics differ (partial table). |
| Completion window (topmost, 8 s auto-close, Open file/folder, Don't show again) + tray balloon when hidden | `app/main.py:678-767`, shown `2765-2767` | `native/main.cpp:1496-1567` (buttons 1515-1519, timer 1526), `show_completion` 1606-1625 | Missing category line + "Verify checksum" button (P2 below). |
| Tray Restore/Exit (double-click restores), close-to-tray | `app/tray.py:111-147`; `app/main.py:3966-3986` | `native/main.cpp:5584-5608`, close hide `5625-5631` | Equivalent. Python also hides child toplevels (`app/main.py:3968-3974`); native only hides the main window. |
| Dark/light theme toggle (persisted) | View → Light mode `app/main.py:1888-1891` | View → Dark theme `native/main.cpp:4866-4868`, handler `5198-5205` | Inverted label, same behaviour. Buttons keep system look (native/README.md:159-161) — cosmetic, P2. |
| Concurrent downloads 1–8 (persisted) | `max_concurrent` default 3 (`app/main.py:129`); no menu in live Python | `native/main.cpp:4881-4892`, handler `5366-5380` | Native-only extra. Not a gap. |
| Global + per-job speed limit, per-host connection limits | Options "Connection" `app/dialogs.py:151-167`; speed prompt paths in `app/main.py:3771-3775` | menu `native/main.cpp:4862-4865`; handlers `5145-5174`, `5207-5220` | Implemented but only as one-line numeric/JSON prompts (P0/P1 partial below). |
| Find in list | Ctrl-F modal find + F3 next `app/main.py:3539-3570`, binds `1790-1791` | live filter edit `native/main.cpp:4961-4966`, Ctrl-F focuses it `5327-5330`, filter `5332-5338`, accelerator `5890` | Different interaction, arguably better; "Find Next" missing (P1). |
| Column-click sorting + persisted column order, hide Rate/ETA/Category | heading sort `app/main.py:1748-1759`, `_sort_by` `3581-3601` | `native/main.cpp:5508-5526` (click), `5492-5507` (drag order persists), menu toggles `4869-4880` | Sort key *set* differs (partial table). |
| Basic site grabber (scan, depth 0–2, check, download selected) | `app/dialogs.py:1586-1800`; entry `app/main.py:3499-3517` | `native/main.cpp:4633-4828` | Projects/stop/max-files/category missing (P1 below). |
| Registration menu (About + disabled "No registration required") | `app/main.py:1941-1943` | `native/main.cpp:4905-4907` | Exact parity, including the disabled item. |

## Missing in native (no counterpart at all)

| # | Gap | Python (live) | Native status | Pri |
|---|---|---|---|---|
| M1 | Browser-capture **File Info prompt** (category, queue, Save As+browse, size probe, description, Remember path, Download Later / Start Download / Cancel, `show_file_info` bypass) | `app/main.py:332-515`; flow `2884-2936` | Native host persists captures directly `native/main.cpp:3935-3962` (`enqueue_capture`) with no prompt; `sync` even returns `enabled:false` with empty policy `3980-3985`. Manual Add URL has no Later button (`ID_LINK_LATER` defined `3397`, never created). | **P0** |
| M2 | **Duplicate-download dialog** (Cancel / Use numbered name / Overwrite, same-name vs same-URL) | `app/main.py:518-553`; `_check_duplicate` `2848-2882`, called from add/file-info/batch/import/grabber/drop (`2913,3012,3408,3488,3512,3535`) | Native silently renames via `unique_output` (`native/main.cpp:3456`, `3950`, `4779`). No prompt anywhere. | **P0** |
| M3 | **Options dialog** (8 tabs: General/File Types/Connection/Save To/Downloads/HTTP Proxy/Site Logins/Sounds) | `app/dialogs.py:72-410`, applied in `app/main.py:3309-3344`; fields enumerated `109-266`, OK handler `353-396` | No Options window. Only scattered prompts: global speed `5145-5157`, per-job speed `5159-5174`, host-threads JSON `5207-5220`, queue limit/retries/schedule JSON `5255-5314`. Startup *loads* `manual_user_agent`, `proxy_url`, `proxy_bypass`, `temp_dir` (`5798-5802`) and `categories` JSON is read for routing (`1684`) — but **no UI edits them**. The download-folder chooser handler exists (`5346-5365`, `ID_DOWNLOAD_FOLDER`) with **no menu/toolbar item reaching it** (no `AppendMenuW`/`CreateWindow` uses that id) — dead UI path. | **P0** |
| M4 | **Scheduler window** (queue list, once/daily schedule, start-on-startup, sync queue, files-in-queue list with drag/button reorder + remove-from-queue, Apply/Close, dirty-close guard) | `app/dialogs.py:628-1368` (schedule tab `734-808`, files tab `810-844`, reorder `1020-1039`, drag `1042-1150`); entry `app/main.py:3259-3289` | Only a free-form JSON schedule prompt for the *selected job's* queue (`native/main.cpp:5290-5314`). Engine side honours the same JSON schema (`schedule_active` `3060-3112`), so this is a UI-only gap. Note `queue_parity.h` already contains pure reorder/assign decisions (README `native/README.md:92-94` says not yet persisted/integrated). | **P0** |
| M5 | **Queues manager dialog** (list with files/state/limit, add, rename, remove with move-to-Main / leave-paused choice, apply limits) | `app/dialogs.py:482-625`; entry `app/main.py:3777-3805` | Native only auto-names new queues "Queue N" and assigns the selected job (`native/main.cpp:5235-5253`); no rename, no remove/delete queue, no limits list. Sidebar has no Queues node either (see P-table). | **P0** |
| M6 | **Batch download** (URL list, `#` pattern range, category, queue, start-immediately) + **batch from clipboard** | dialog `app/dialogs.py:415-479`; `app/main.py:3420-3436` | Tasks menu native has only Add/Grabber/Exit (`native/main.cpp:4841-4844`). No batch, no clipboard path. | P1 |
| M7 | **Export / Import jobs** (text + MyDM JSON) | menu `app/main.py:1842-1849`; `export_jobs`/`import_jobs` `3438-3497` | No menu items, no handlers. | P1 |
| M8 | **Drop target** window | `app/dialogs.py:1803-1826`; `app/main.py:3519-3537` | "Show drop target" absent from native Tasks menu. | P1 |
| M9 | **Per-download progress dialog** (status/size/rate/ETA/resume, segment bar + per-connection slots, Pause/Cancel, hide-details) | `app/main.py:770-1013` (`DownloadProgressDialog`); opened on start/resume/redownload/file-info `2976-2992,2930-2933,2572`; `progress_view` normal/minimized/none `app/dialogs.py:202-211` | No progress window. Native shows rate/ETA in list columns + a read-only details EDIT (`native/main.cpp:5042-5044,5059-5062`) — no segments, no per-connection slots, no Pause/Cancel from a progress view. | P1 |
| M10 | **File Properties dialog** (type/status/size, Save To + Move, address, editable description, source-page link, referer, Open) | `app/main.py:556-656`; `_properties` `2618-2622` | No Properties item anywhere. Native `Row` has no description field at all (`native/main.cpp:197-206`) and no description column — editable description needs a schema/Store addition, not just a dialog. | P1 |
| M11 | **Manual refresh-link flow**: prompt for original page if missing, confirm, "Waiting for new data" window, yes/no "is this the new address?" offer, error-dialog refresh offer on failed resume | `app/main.py:659-675` (waiting window), `3134-3247` (offer/claim/process/`refresh_link`), error offer `2950-2969` | Engine refresh is automatic and invisible (`refresh_expired_link` `native/main.cpp:2920-3017`); no manual command, no waiting window, no offer confirmation. | P1 |
| M12 | **Check for updates…** UI (feed check, no-update dialog, offer with notes/size, skip-version persistence) | Help item `app/main.py:1937`; flow `3867-3937`; feed logic `app/updater.py:49-133` | Help menu has only "About this preview" (`native/main.cpp:4904`, handler `5464-5472` which itself says updates are not implemented). `native/update_parity.h` (this task) now supplies the pure decision layer, but there is no native UI/feed/download wiring yet. | P1 |
| M13 | Help submenu contents: Help contents, Tutorials, Scheduler and queues, Grabber Help, Tip of the Day, MyDM Home Page, Contact Support, Tell a Friend | `app/main.py:1928-1940`, handlers `3832-3865,3939-3942` | Native Help = single About item. (Several Python handlers are themselves just info dialogs, e.g. tutorials aliases help `3839-3840`, contact aliases homepage `3864-3865` — cheap to mirror.) | P2 |
| M14 | Toolbar customization: show/hide + reorder buttons, Large/Small/Default size; Font chooser + reset; Language item (disabled) | Toolbar dialog `app/dialogs.py:1455-1514`, `app/main.py:3666-3677,3723-3746`; Font `app/dialogs.py:1517-1550`, `app/main.py:3748-3762`; language `1927` | Native toolbar is fixed buttons (`native/main.cpp:4916-4948`); font is the stock GUI font (`4836`). Language item absent (also disabled/no-op in Python — lowest value). | P2 |

## Partially different (exists, but behaviour/content diverges)

| Area | Python (live) | Native | Divergence |
|---|---|---|---|
| Tasks menu | Add, **Batch, Batch-from-clipboard, Grabber, Show drop target**, Export▸, Import▸, Exit (`app/main.py:1835-1851`) | Add, Grabber, Exit (`native/main.cpp:4841-4844`) | See M6–M8. |
| File menu | Download Now, **Stop Download**, Pause Download, Remove, **Redownload**, Open file/folder, **Properties…** (`1852-1861`) | Download Now, Pause, Remove, Open file/folder (`4845-4850`) | No Stop-as-distinct-item (Pause covers it), no Redownload, no Properties. |
| Downloads menu | Pause All, Stop All, Delete All Completed, Find/Find Next, **Scheduler…, Queues…**, Start/Stop queue **per named queue**, **Speed Limiter▸ (Turn on/off/Settings…)**, **Options…** (`1862-1886`) | Pause selected, Stop all, Delete All Completed, Find, Start/Stop queue (single current queue), Completion-notifications check, Global/Job speed prompts, Host limits, Concurrent▸, Queues▸ (new/limit/retries/schedule for selected job's queue) (`4851-4902`) | No Scheduler…/Queues…/Options… entries; Start/Stop queue are not per-queue submenus; no limiter on/off toggle (setting global speed 0 implicitly toggles it, `5152-5155`); no Find Next. |
| View menu | **Light mode** check, **Show/Hide categories**, **Arrange files▸** (12 sort keys + Descending), **Toolbar▸** (sizes + Show/hide buttons…), **Customize columns…**, **Categories…**, **Details** toggle, **Font▸**, Language (disabled) (`1887-1927`) | Dark theme check, **Columns▸** (Rate/Time left/Category only), plus nothing else (`4866-4880`) | Most of View is missing; sort is via column clicks instead of Arrange files (below). |
| Toolbar buttons | 12 actions incl. **Options, Scheduler, Tell a Friend**; Start/Stop Queue have **per-queue dropdown pickers**; customizable (`app/main.py:76-90,1528,1606-1638,1651-1677`) | 9 fixed buttons, no Options/Scheduler/Tell-a-Friend; Start/Stop queue act on the single global `queue_running` flag (`native/main.cpp:4940-4948`, handlers `5390-5401`) | Missing 3 buttons; queue buttons are not per-queue. |
| Row context menu | Open, **Open with…**, Open folder, **Move/Rename (Ctrl-M)**, **Redownload**, Resume/Stop, **Refresh download address**, Remove, **Add to queue▸ / Move to queue▸**, **Remove from queue**, **On Double click▸**, Properties (`app/main.py:2321-2393`) | Open file, Open folder, Stop, Resume, Remove entry (keep files), Speed limit…, Assign to queue▸ (`native/main.cpp:5545-5577`) | Missing Open with, Move/Rename, Redownload, Refresh link, Add-vs-Move distinction, Remove from queue, double-click choice, Properties. |
| Double-click action | Configurable: Properties (default) / Open file / Open folder / Nothing (`app/main.py:2382-2414`) | Always Open file (`native/main.cpp:5579-5580`) | Behavioural divergence, not just missing menu. |
| Remove flow | Multi-select; confirm dialog with "Completely remove downloads" → send files to Recycle Bin (`app/main.py:3069-3127`) | Single row; YES/NO confirm, record-only, files always kept (`native/main.cpp:5435-5450`) | No multi-select (list is `LVS_SINGLESEL` `5005` vs Python `selectmode="extended"` `1747`), no recycle-bin option. |
| Multi-select + keyboard | Extended selection; Ctrl-A select all, Esc clear, Delete remove, Return open, Ctrl-M move/rename (`app/main.py:1769-1773`) | Single selection; only Ctrl-F accelerator (`native/main.cpp:5890`). No Delete/Return/Ctrl-A/Esc/Ctrl-M handling in the list proc. | P1 (paired with context menu above). |
| Sidebar categories | Dynamic categories + **Grabber projects** node (open/delete project) + **Queues** node with per-queue `queue:(count)·Running/Stopped` children and queue context menu (`app/main.py:1710-1739,1960-2089`), Show/Hide categories toggle (`3572-3579`) | Fixed enum All/Unfinished/Finished/Media/Documents/Compressed/Programs/Other (`native/main.cpp:1073-1108`), tree built `4976-4996` | No Music/Images split (Media merges), no custom categories in tree, no Grabber-projects node, no Queues node/context menu, no show/hide toggle. Custom `categories` JSON affects routing folders only (`1663-1684`). |
| Columns shown | File Name, Size, Status, Time left, Transfer rate, **Last Try Date, Description** (+ hidden id) (`app/main.py:66-72`); full Columns dialog incl. widths (`app/dialogs.py:1371-1452`) | File name, Size, Status, **Progress, Downloaded**, Rate, Time left, **Source, Category** (`native/main.cpp:5041-5044`); only 3 columns toggleable via menu (`4869-4880`), drag-reorder persists (`5492-5507`) | Different column set: native adds Progress/Downloaded/Source/Category, lacks Last Try Date/Description (native schema has no description/date fields to show). No widths dialog. |
| Sort keys | 12 arrange keys: added/name/size/status/eta/rate/date/desc/queue/path/referer/parent + descending (`app/main.py:1898-1912,3603-3623`) | Column-click sort over the 9 native columns, persisted (`native/main.cpp:5508-5526`) | Fewer/different keys; no Arrange-files menu, no date/description/queue/path/referer/parent sorts. |
| Queue schedule *editing* | Scheduler window (above) | Raw JSON prompt; invalid JSON silently ignored (`native/main.cpp:5302-5312` parses object or does nothing) | Engine parity exists; editing UX is the gap. Also note native `schedule_active` treats an unparseable/disabled schedule as "runs" (`3061-3067`) — fail-open at engine level, unlike the fail-closed updater rules in `update_parity.h`. |
| Category management | View → Categories… picker + Category Properties dialog (name/extensions/folder) (`app/main.py:3701-3721`, `app/dialogs.py:1553-1583`) | No UI; custom rules only via hand-edited native settings JSON (`native/main.cpp:1684`) | P1. |
| Grabber dialog | Project name, Start page, Scan/**Stop**, Page levels, **Max files**, progress line, Check/Uncheck all, **Save project**, category column, project load (`app/dialogs.py:1606-1666`) | Page URL, Depth, Scan, list (File/Type/Title/Source), Select all, Download selected, Close (`native/main.cpp:4653-4681`); cancel only by destroying window (`4793-4795`); scan caps hardcoded 200 files/120 s (`4732-4737`) | No projects, no stop button, no max-files field, no category column, no progress text, no duplicate check on add (`4769-4785` adds directly). |
| Completion window content | filename, size · category, path, optional Verify checksum, Don't show again (`app/main.py:699-719`) | filename, size text, path, Open/Folder/Don't-show (`native/main.cpp:1511-1519`) | No category/checksum. P2. |
| Sounds on complete/error | Options Sounds tab `.wav` browse (`app/dialogs.py:248-266`); played on transitions (`app/main.py:2697-2699`) | No sound support found in `native/main.cpp`. | P2 (part of M3 Options tab). |
| Details pane | Toggleable (persisted `show_details`), URL + progress bar + segment caption (`app/main.py:1793-1800,3249-3257`) | Always-visible read-only details EDIT + separate status STATIC (`native/main.cpp:5059-5065`) | No toggle, no progress bar. P2. |
| Help/About text | About shows version/channel/IPC/downloads + folder (`app/main.py:3944-3952`) | About is a static preview disclaimer (`native/main.cpp:5464-5472`) | Content differs appropriately for a preview; keep distinct until replacement. P2. |

## Top gaps — exact `native/main.cpp` integration points

Ordered by user impact. "Integration point" = where the new UI would attach,
following the existing patterns in the file (window-proc registration like
`open_add_link` at `3625-3651` / `open_grabber` at `4803-4828`, prompt dialog
at `4350-4443`, menu construction in `WM_CREATE` at `4837-4915`, command
dispatch in `window_proc` `5122-5474`, context menu at `5545-5577`).

1. **Capture File Info prompt + Download Later (M1, P0).**
   Attach after `enqueue_capture` persists (`native/main.cpp:3935-3962`):
   posting a new `WM_APP+n` message (next to `WM_UPDATED` at `1049`) from
   `enqueue_capture` instead of only `WM_UPDATED` at `3961`, handled in
   `window_proc` beside `WM_UPDATED` (`5117-5121`). New dialog proc modelled
   on `add_link_proc` (`3509-3624`) reusing the existing probe
   (`schedule_link_probe`/`launch_link_probe` `3418-3444`) and the currently
   unused `ID_LINK_LATER` (`3397`) for the Later button. Persist-before-ack
   must be preserved: the host ack path (`native_message`, `4083-4093`,
   `4295-4301`) already persists via `store.add_capture` before replying —
   the prompt edits category/queue/path/description and chooses
   start-vs-later *before the row starts*, it must not delay the ack.
   Requires a `description` column/`Row` field first (absent today, `197-230`).

2. **Duplicate dialog (M2, P0).**
   Single choke point: `unique_output` callers `submit_link` (`3456`),
   `enqueue_capture` (`3950`), grabber add (`4779`). Replace silent rename
   at those calls with a prompt (new proc near `prompt_proc` `4350-4443`,
   buttons Cancel / Use numbered name / Overwrite mirroring
   `app/main.py:539-546`), returning the Python `_check_duplicate` (`2848-2882`)
   semantics: prompt only for in-list clashes, auto-number for on-disk-only.

3. **Options dialog (M3, P0).**
   New menu item in the Downloads menu block (`native/main.cpp:4851-4865`,
   next to the speed prompts) with a new ID beside `ID_GRABBER` (`1072`),
   handler beside `ID_GLOBAL_SPEED` (`5145`). New tabbed window proc
   following the `open_grabber` registration pattern (`4803-4828`). Fields
   map 1:1 onto settings already loaded at startup (`5784-5824`):
   `download_dir`, `temp_dir`, `manual_user_agent`, `proxy_url/-bypass`,
   `global_speed`/`speed_limiter_on`, `max_concurrent`, `theme`,
   `show_completion_notifications`, `sort_column/-ascending`, plus the
   Python-only tabs (General/File Types/Downloads/Logins/Sounds from
   `app/dialogs.py:109-266`) which need new native settings keys.
   Wire the orphaned `ID_DOWNLOAD_FOLDER` chooser (`5346-5365`) into the
   Save To tab instead of leaving it unreachable. On OK, re-apply like
   Python `settings()` (`app/main.py:3309-3344`): proxy is already applied
   per-session via `apply_proxy` (`native/main.cpp:1651-1661`), limiter via
   `app->limiter` (`5145-5157` pattern).

4. **Scheduler window (M4, P0).**
   Add "Scheduler…" to the Downloads menu (`native/main.cpp:4856-4857`
   area) and a top-level handler near `ID_QUEUE_SCHEDULE` (`5290-5314`),
   replacing the JSON prompt there. The persisted JSON schema already
   matches Python (`schedule_active` `3060-3112` parses `once:start_at/stop_at`,
   `daily:time/stop_time/days`), and `Store::set_queue_schedule` (`506`),
   `save_queue` (`450`), `assign_queue` (`556`) exist — but there is **no**
   Store reorder/remove-from-queue/delete-queue/rename method in
   `main.cpp`, so the Files tab (reorder `app/dialogs.py:1020-1150`,
   remove `1152-1165`) needs new Store methods (the pure decisions already
   exist in `queue_parity.h:159-242`, explicitly not yet integrated per
   `native/README.md:92-94`). Window proc modelled on `grabber_proc`
   (`4633-4801`): queue treeview + files listview.

5. **Queues manager + queue tree/context (M5, P0).**
   Add "Queues…" beside Scheduler (same menu block) with a dialog modelled
   on `QueueDialog` (`app/dialogs.py:482-625`); rename/remove need new Store
   methods (see #4). Cheaper interim: replace the auto-name behaviour in
   `ID_NEW_QUEUE` (`5235-5253`) with `prompt_number`-style name+limit entry
   (`prompt_proc` `4350-4443` pattern). Sidebar Queues node: add a
   `View`-like enum branch — the tree is built at `4976-4996` with
   `View` (`1073`) and selection handled at `5481-5491`; queue nodes require
   a new item kind there plus a `WM_NOTIFY` right-click branch (tree
   currently has none), mirroring `app/main.py:2040-2078`.

6. **Batch / clipboard / drop target (M6, M8, P1).**
   Three new Tasks-menu items at `native/main.cpp:4841-4844`, handlers beside
   `ID_GRABBER` (`5175-5178`). Batch dialog: new proc near `prompt_proc`;
   on Add, loop `store.add` + `unique_output` exactly like grabber's
   download-selected (`4769-4785`) but through the duplicate prompt (#2) and
   category routing (`category_folder` `1663-1684`). Clipboard variant only
   adds `OpenClipboard`/`CF_UNICODETEXT` prefill. Drop target: small
   topmost window modelled on the completion popup (`show_completion_window`
   `1569-1604`).

7. **Row actions completion (M10, M11, context menu, P1).**
   Extend the popup built at `5545-5571` (Open with / Move-Rename /
   Redownload / Refresh link / Remove from queue / Properties /
   On-Double-click▸) with new IDs near `1071-1072`, dispatching through the
   existing `SendMessageW(hwnd, WM_COMMAND, action, 0)` at `5576` into new
   cases in the `5122-5474` cascade near `ID_OPEN`/`ID_REMOVE` (`5421-5450`).
   Route `NM_DBLCLK` (`5579-5580`) through a persisted double-click setting
   instead of hardcoding `ID_OPEN`. Properties dialog: new proc near
   `prompt_proc` (`4350`), but description editing is blocked on the missing
   schema field (#1). Manual refresh-link: new command calling the engine
   refresh (`refresh_expired_link` `2920`) plus a waiting-window proc
   modelled on `done_proc` (`1496-1567`); the offer-confirmation and
   error-prompt flows (`app/main.py:2959-2964,3184-3192`) have no native
   hook yet. Multi-select (prerequisite for batch row ops): change
   `LVS_SINGLESEL` (`5005`) to multi-select and audit `selected()`/
   `selection_changed()` callers — every handler from `5382-5463` currently
   assumes one row.

8. **Check for updates UI (M12, P1) — decision layer now exists.**
   Add Help-menu item beside `native/main.cpp:4904`, handler beside
   `ID_HELP` (`5464`). The dialog itself (available / up-to-date / skip)
   should be driven purely by `update_parity.h` decisions
   (`validate_manifest`, `verify_staged`, `install_decision`,
   `rollback_decision` — see that header's fail-closed contract); no
   download/install wiring exists in the preview yet, and none was added
   by this task. Registration/host switching must stay out of this flow.

9. **Smaller items (P1/P2), same attachment pattern.**
   Export/Import (M7): Tasks-menu submenus at `4841-4844` + file dialogs via
   the existing `SHBrowseForFolderW` pattern (`5346-5365`). Progress dialog
   (M9): new proc registered like `done_proc` (`1569-1578`), opened from
   `submit_link` (`3500-3506`) and `ID_RESUME` (`5403-5419`), fed by `Row`/
   `Segment` (`197-211`). Grabber completion (projects/stop/max-files):
   extend `grabber_proc` (`4633-4801`) — add controls in `WM_CREATE`
   (`4653-4681`), a stop button setting `state->cancel`, and project
   persistence (no Store support today). Columns dialog + Categories
   manager + toolbar/font customization (M14, partial rows): View-menu
   additions at `4866-4880` with handlers in the `5179-5206` region.
   Find Next (F3): second accelerator beside `5890` + next-match walk over
   `app->shown`. Sounds/checksum-button (P2): Completion `done_proc`
   (`1515-1519`) gains buttons; sound playback would hang off
   `check_completions` (`1627-1634`).

## Explicitly out of scope / untouched

Installer/host switching remains untouched: this audit and
`native/update_parity.h` do not modify `native/main.cpp`, the Python
production code, the extension, the native messaging host registration
(`com.mydm.preview.host` vs installed `com.mydm.host`), or any installer.
The updater header is decision-only — no network fetch, no process launch,
no registry or registration switch, no running-exe overwrite. It is not
wired into the preview UI yet (gap M12/#8 above).

## Implementation status — P0 pure decision models (M1/M2/M3)

`native/ui_parity.h` (header-only, no Win32/network/disk) now supplies the
decision layer for M1–M3; **actual Win32 dialog construction in
`native/main.cpp` is still pending**, as is every Store schema change.
`native/main.cpp`, existing tests, Python production code and the extension
were not touched by this step. Line numbers below were re-verified against
the current `native/main.cpp` (the M-table/#1–#9 line refs above predate
some growth of the file and are superseded by these for M1–M3).

Tests: `tests/test_native_ui_parity.py` — 13 tests pass (zig C++17 harness,
12 scenarios + header purity). Run:
`python -m unittest tests.test_native_ui_parity`.

### APIs (`namespace ui_parity`)

| Model | API | Python behaviour mirrored |
|---|---|---|
| Duplicate | `classify_duplicate(rows, candidate, target_exists_on_disk, extra_taken_paths)` → `DuplicateDecision{DuplicateKind none/in_list_duplicate/on_disk_conflict, prompt_kind same_url/same_name, match_ids, has_completed_match, has_active_match, display_name/source/size, suggested_numbered_filename}`; `apply_duplicate_choice(decision, cancel/numbered/overwrite)` → `DuplicateOutcome{proceed, final_filename, remove_ids, remove_on_disk_file}` | `app/main.py:2848-2882` `_check_duplicate` + `DuplicateDialog` `518-553`: prompt only for same normalized dir + same filename (case-insensitive); `same_url` via `rstrip('/')` equality; dialog rows from `matches[0]` (Source = `source_url or url`); cancel → abort, overwrite → remove ALL matches + delete on-disk target, numbered → `unique_path` ` (n)` numbering incl. `.tar.gz` multi-part split (`core/utils.py:239-259`) and the `known`-set quirk (every row joined to `dest_dir`); on-disk-only → auto-number, no prompt. Status (completed/active) is exposed for dialog warnings only — Python ignores it. |
| Capture prompt | `decide_capture_prompt(capture, settings, channel, resolved_dest_dir, inferred_category)` → `CapturePromptDecision{prompt_required/auto_accept_start/auto_reject, CaptureRoute, PromptFields}`; `apply_capture_prompt_choice(decision, start/later/cancel, edited_fields, remember_checked)`; helpers `sanitized_prompt_headers`, `capture_is_stream_manifest` | Routing: only the explicit `/file-info` channel (`CaptureChannel::file_info`, extension `showFileInfo` / manual refresh-offer separation `app/main.py:3154-3162`) can prompt, and only when `show_file_info` is on (`app/main.py:2884-2893`); observed takeover, manual context-menu, bulk and HLS all use `/enqueue` (`app/ipc.py:221-251`) and auto-accept regardless of `show_file_info`/`observed`/`manual`. Prompt path: category inference `2895-2900` (`Video` fallback when a source page exists), empty filename → `download.mp4` (`FileInfoDialog:346`), queue editable only with `show_queue_panel` else `"Default"` (`501-515`), URL/referer/source/cookies always from the original data, result fields stripped, cancel → drop, later → paused, start → resume this job only (`2904-2936`). Bypass path: `filename_from_url` + forced start (`2885-2891`). Size unknown never changes the decision (dialog always probes, `464-499`). Sanitized fields carry only `app/capture.py` safe headers (≤2048, CR/LF dropped); Cookie/Authorization can never enter prompt defaults — dedicated cookies are a caller-side bool only. Manifests reject only under the native `manifests_supported=false` default, mirroring `normalize_capture`'s `allow_manifest=false` gate in `main.cpp` (Python handles manifests on the media path instead). |
| Options validation | `validate_options(OptionsInput)` → `OptionsResult{normalized, issues[], valid()}` (`OptionIssueCode` + severity); `parse_host_threads_text` (`app/dialogs.py:398-409` verbatim); `global_speed_kb_to_bytes`/`bytes_to_kb` (`dialogs.py:158-159,357`); `validate_categories_json` | `threads` 1..32 default 8 (`dialogs.py:356`, `app/config_store.py:107`); `max_concurrent` 1..8 native clamp (Python `config_store.py:108` allows 1..16 — native is stricter, defaults 3); global speed ≥0, capped 1 GiB/s (native `globalSpeed` bound), effective speed 0 while limiter off (`app/main.py:3340-3341`); per-host threads 1..32 clamp/drop (`dialogs.py:398-409`); download dir non-empty error and temp dir non-empty error only when `temp_dir_required` (Options OK `dialogs.py:362-365`; native load treats empty temp as legal, `main.cpp:6011,6015-6019`); proxy host/port strict parse (scheme/host/optional port 1..65535, no userinfo/path — stricter than Python, which passes the string to urllib `core/network.py:33-50`; bypass split/lowercase mirrors `configure_proxy`); manual UA control-char error + 2048 clip (`app/capture.py:53-67`); theme `dark/light` else dark and `progress_view` `normal/minimized/none` else normal (`config_store.py:119-122`); categories must be the native JSON **array** shape (`main.cpp:1821-1887` router) — the Python persisted `{name:{folder,extensions}}` dict (`app/main.py:1191-1216`) is rejected with guidance to convert; unsafe folders (absolute/`..`) fall back to the category name mirroring Python `safe_folder`. |

### Exact `native/main.cpp` integration points (current lines)

1. **M1 capture prompt — `enqueue_capture` hook.**
   `enqueue_capture` is defined at `native/main.cpp:4139-4167` (persist via
   `store.add_capture`, `PostMessageW(WM_UPDATED)` at `4164-4165`); its
   callers are the media action (`4297`), batch loop (`4489`) and enqueue
   action (`4505`) inside `native_message` (`4169-4509`).
   `normalize_capture` (`4089-4136`) already produces the fields
   `decide_capture_prompt` needs, but the native `Capture` struct
   (`4082-4085`) has no `source_url`/`category`/`description`/`file_size` —
   those must be added (from `capture_parity::Capture`) before the model
   can be fed completely. Integration shape: for the `/enqueue`-equivalent
   actions, call `decide_capture_prompt(..., direct_enqueue, ...)` and
   keep today's persist-before-ack behaviour (the host must ack without
   waiting for a dialog); for a future `file-info` action, post a new
   `WM_APP+n` message from around `4164` (next to `WM_UPDATED`, defined
   `1186`) instead of only `WM_UPDATED`, handled in `window_proc` beside
   the `WM_UPDATED` case, with a new dialog proc modelled on
   `add_link_proc`/`open_add_link` (`3826+`) reusing `probe_size`
   (`4059+`). `apply_capture_prompt_choice` then maps start/later/cancel
   onto persist-as-queued / persist-paused / drop. Still blocked on the
   missing `description` column in `Row` (`199-210`) / `native_jobs`
   schema (`230-234`) for the editable Description field.
2. **M2 duplicate dialog — `unique_output` call sites.**
   `unique_output` is defined at `native/main.cpp:1140-1158`; call sites
   are `add_from_input` (`3539+`, call at `3576`), `submit_link`
   (`3646+`, call at `3657`), `enqueue_capture` (call at `4154`) and the
   grabber download-selected handler (call at `4983`). At each site the
   caller should first build `ExistingDownload` rows from `Store::rows()`
   (`Row` at `199-210`) and call `classify_duplicate` with
   `GetFileAttributesW` facts for `target_exists_on_disk` plus probed
   on-disk numbered candidates in `extra_taken_paths`; only
   `in_list_duplicate` shows the dialog (new proc near `prompt_number`
   at `4607+`, buttons Cancel / Use numbered name / Overwrite mirroring
   `app/main.py:541-546`), then `apply_duplicate_choice` decides the
   final path (replacing today's silent `unique_output` rename), the
   `remove_ids` deletions (overwrite) and the on-disk target removal.
   Note `unique_output` also avoids `.part` files and `path_in_use`
   collisions, which Python's `unique_path` does not check — pass those
   paths via `extra_taken_paths` to preserve native safety.
3. **M3 Options dialog — settings load/save sites.**
   Load site (startup, in `wWinMain`): `native/main.cpp:5994-6028` —
   `show_completion_notifications` (`5994`), `theme` (`5995`),
   `speed_limiter_on`/`global_speed` (`5996-5998`), `manual_user_agent`
   (`6007-6008`), `proxy_url`/`proxy_bypass` (`6009-6010`), `temp_dir`
   (`6011`, validated `6015-6019`), `download_dir` (`6020-6025`),
   `max_concurrent` clamped 1..8 (`6026-6028`); Store accessors are
   `Store::setting` (`399`) / `set_setting` (`411`). Save sites are the
   scattered handlers an Options dialog must replace/centralise:
   completion toggle (`1685`, `5342`), native-message `globalSpeed`
   (`4213-4214`), global-speed prompt (`5351-5358`), `theme` (`5405`),
   `host_threads` JSON (`5413-5422`, read back by `host_thread_limit`
   `1973-1992`), orphaned download-folder chooser `ID_DOWNLOAD_FOLDER`
   (`5552-5571`, saves at `5562`), `max_concurrent` menu (`5572-5587`,
   saves at `5576`). Integration shape: new Downloads-menu "Options…"
   item + dialog proc (registration pattern of `open_grabber` `5007+`);
   on OK build an `OptionsInput` from the fields (`temp_dir_required=false`
   to match native load semantics, or true for strict Python Options-OK
   parity — decide once), call `validate_options`, block saving on
   `!valid()`, persist `NormalizedOptions` via `set_setting` (including
   the rebuilt `categories` JSON from `validate_categories_json`, whose
   array shape `category_folder` at `1803-1900` already reads at `1821`),
   then re-apply like Python `settings()` (`app/main.py:3309-3344`):
   `apply_proxy` (`1788+`), limiter (`5996-5998` pattern), folder/temp
   fields on `App` (`1288,1308`).

### Remaining gaps after this step

Actual Win32 dialog construction for all three models (File Info modal,
duplicate prompt, tabbed Options) is still pending, as are: the
`description`/`source_url`/`category` schema fields on native `Row`
(M1), wiring `show_file_info`/queue-panel settings into the native
`sync` response (today `enabled:false`, `4184-4189`), converting the
Python dict-shaped `categories` config to the native array shape on
migration, and the M4/M5 Scheduler/Queues window construction (their
pure decisions already exist in `native/queue_parity.h`). No behaviour
of the running preview changes until `main.cpp` calls these models.

## Implementation status — Win32 dialogs for M1/M2 (Task 1, not yet wired)

`native/ui_dialogs.h` (header-only, `namespace ui_dialogs`) now implements
the two modal windows on top of the `ui_parity.h` models, following
`main.cpp`'s custom-window prompt pattern (`prompt_proc`/`prompt_number`,
currently `native/main.cpp:4960-5053`): each dialog registers its own class
once (`MyDMNativeDuplicateDialog`, `MyDMNativeFileInfoDialog`), disables the
parent for the modal loop, pumps `IsDialogMessageW`, consumes `WM_QUIT` via
`WM_DESTROY -> PostQuitMessage` (the outer loop never sees it), treats
`WM_CLOSE`/Esc as Cancel, then re-enables/refocuses the parent. No
MessageBox is used for either main dialog, and there is no Store/SQLite/
network dependency. **Neither dialog is wired into `native/main.cpp` yet**
(no `#include "ui_dialogs.h"` there, no call sites changed, preview
behaviour unchanged); `native/main.cpp`, `native/ui_parity.h`, existing
tests and Python production code were not touched by this task. Line
numbers below were re-verified against the current `native/main.cpp` and
supersede the older M-table refs for M1/M2.

Tests: `tests/test_native_ui_dialogs.py` — 6 tests pass (zig C++17
`-Wall -Wextra -Werror` harness taking exact function pointers for all
four entry points, exercising only the pure builders; no windows are
opened). Existing `tests/test_native_ui_parity.py` still passes (13 tests).
Run: `python -m unittest tests.test_native_ui_dialogs tests.test_native_ui_parity`.

### APIs (`namespace ui_dialogs`)

| Dialog | API | Python behaviour mirrored |
|---|---|---|
| Duplicate | `show_duplicate_dialog(HWND, const DuplicateDialogInput&)` and convenience `show_duplicate_dialog(HWND, const ui_parity::DuplicateDecision&)` → `ui_parity::DuplicateChoice{cancel, numbered, overwrite}`; builders `make_duplicate_dialog_input(decision)`, `format_size_display(bytes)` (mirrors `core/utils.py:307-316`). `DuplicateDialogInput`/`DuplicateExistingRow` are plain display strings (filename/path/date/size/source/status per existing row, plus candidate name/path/URL and the suggested numbered name). Caller applies the result with `apply_duplicate_choice`. | `DuplicateDialog` `app/main.py:518-553` + `_check_duplicate` `2848-2882`: headline is the same-URL vs same-name text; Python shows only `matches[0]` (Name/Size/Source), this dialog shows every match row (the native widening the audit called for — overwrite removes all of them) plus the candidate and suggested numbered name. Buttons: Overwrite (default) / **Save with numbered name** (Python label: “Use numbered name”) / Cancel. |
| File Info | `show_file_info_dialog(HWND, const FileInfoDialogInput&)` and convenience `show_file_info_dialog(HWND, const ui_parity::CapturePromptDecision&, category_choices, queue_choices)` → `FileInfoDialogResult{ui_parity::CapturePromptChoice{start, later, cancel}, edited PromptFields, remember_checked}`; builders `make_file_info_dialog_input(decision, ...)`, `sanitized_edited_fields(fields)`, `file_info_acceptance(decision, result)` (wraps `apply_capture_prompt_choice`). Controls: read-only URL, editable category combobox, queue combobox only when `queue_visible` (enabled only when `queue_editable`), editable file-name, read-only destination (full Save-As path) with Browse (`GetSaveFileNameW`, `-lcomdlg32` already linked in `native/build.ps1:33`), caller-supplied size line, remember checkbox only when `remember_visible`, editable description; buttons Start Download (default) / Download Later / Cancel. | `FileInfoDialog` `app/main.py:332-515` + `show_file_info` `2884-2936`: `_finish` semantics — URL/referer/source always from the original data, queue forced to `Default` when the panel is hidden, description stripped on accept, remember only on the prompt path. Python probes size in-dialog (`464-499`); here the caller supplies `size_display` (integration can probe via `probe_size` `native/main.cpp:4465` before showing, or reuse the Add-URL async probe), so the header never touches the network. Credentials cannot be represented: there is no cookie-string field anywhere in the input — only `bool has_dedicated_cookies` — and outgoing `safe_headers` are re-run through `sanitized_prompt_headers` on build and on collect, so a hand-built `PromptFields` carrying Cookie/Authorization values is stripped before it can leave the dialog. |

### Exact `native/main.cpp` integration steps (current lines)

Prerequisite for both: add `#include "ui_parity.h"` and
`#include "ui_dialogs.h"` near the other parity includes
(`native/main.cpp:32-38`; neither is included today). Class registration is
lazy/static inside the header, so no `wWinMain` registration step is needed.

1. **M2 duplicate — UI-thread call sites first.** Replace the silent
   `unique_output` rename (`native/main.cpp:1293-1311`) at the three
   UI-thread calls — manual toolbar input `add_from_input` (call at
   `3903`), Add URL dialog `submit_link` (call at `3984`), grabber
   download-selected (call at `5389`) — with: build `ExistingDownload`
   rows from `Store::rows()` (`Row` at `200-211`: id/url/filename/path/
   status/size; `dest_dir` = dirname of path, `source_url` parsed from
   the stored Referer header if wanted), probe `target_exists_on_disk`
   plus `.part`/`path_in_use` paths for `extra_taken_paths`, call
   `classify_duplicate`; only `in_list_duplicate` opens
   `ui_dialogs::show_duplicate_dialog`; `apply_duplicate_choice` then
   gives final filename, `remove_ids` deletions and on-disk target
   removal (overwrite) — `none`/`on_disk_conflict` keep today's
   auto-number behaviour with no dialog.
2. **M2 duplicate — browser enqueue path.** `enqueue_capture`
   (`native/main.cpp:4545-4573`, `unique_output` call at `4560`) runs on
   the native-message pipe thread, not the UI thread, so it must not
   open the modal directly: post a new `WM_APP+n` message (next to
   `WM_UPDATED`, `1339`) carrying a heap-allocated decision, handle it
   in `window_proc` beside `WM_UPDATED`, and apply the outcome there.
   That requires a persist-before-ack placeholder row (paused), updated
   or deleted when the user answers — the same shape as step 3 — because
   the host ack path must not block on a human.
3. **M1 File Info — browser paths.** Native `Capture` (`4488-4491`) has
   only url/filename/headers/referer/cookies/capture_id/method;
   `normalize_capture` (`4495-4542`) must also surface `source_url`,
   `category`, `description`, `file_size`, `mime_type`, manifest and
   header facts from `capture_parity::Capture` to feed
   `decide_capture_prompt`. For a future `file-info` action (today's
   `sync` returns `enabled:false` with an empty policy, `4590-4595`):
   decide on the pipe thread, post prompt-required decisions to the UI
   thread as in step 2, probe size (`probe_size` `4465`), show
   `show_file_info_dialog`, then `file_info_acceptance` maps
   start → resume this job only, later → persist paused, cancel → drop
   the placeholder; `remember_category_path` persists a new
   `category_paths` setting. Direct-enqueue actions keep today's
   immediate persist-before-ack with no dialog. `show_file_info` /
   `show_queue_panel` have **no native load/save sites yet** (startup
   load is `6401-6436`; `Store::setting`/`set_setting` at `400`/`412`) —
   add keys and wire them into `sync` as part of this step.
4. **M1 File Info — manual Add URL.** `add_link_proc` (`4037-4152`)
   creates only Add/Cancel (`4082-4085`); `ID_LINK_LATER` (`3925`) is
   still never created. Either add the Later button there (persist
   paused in `submit_link` `3973-4036` instead of starting) or, in
   `submit_link` after validation and before `store.add` (`4020`), run
   `decide_capture_prompt(..., file_info, ...)` and show
   `ui_dialogs::show_file_info_dialog` with the already-probed
   `inspect_link` result (`3787`, fed by `schedule_link_probe`/
   `launch_link_probe` `3946-3972`) as `size_display`. Python's manual
   add dialog and the capture File Info dialog are separate surfaces;
   do not conflate their Later semantics without that mapping.

### Schema fields still needed before wiring

`Row`/`native_jobs` (`200-211`, `231-236` plus the ALTER migrations from
`254` on) still lack: `description` (editable File Info field — blocks
M1), `source_url`, `category`, an explicit `dest_dir` (currently derived
from `path`), and any date column to fill `date_display` (created/last-try;
Python shows Last Try Date). Settings still needed: `show_file_info`,
`show_queue_panel`, remembered `category_paths`. Native `Capture` needs
the source/category/description/size facts listed in step 3.

### Remaining gaps after this step

Options (M3), Scheduler (M4) and Queues (M5) dialogs are **not** in this
task and remain unimplemented windows (their pure models/validation in
`ui_parity.h`/`queue_parity.h` already exist). Also still open: the
schema/settings fields above, wiring `show_file_info`/queue-panel into
`sync`, async (non-blocking) size probing inside the File Info dialog,
the pipe-thread placeholder-row design in steps 2–3, and any live
window testing — the harness intentionally never opens a real window, so
layout/focus behaviour is compile-verified only.

## Implementation status — duplicate dialog wired into manual adds (M2)

`native/main.cpp` now includes `ui_parity.h`/`ui_dialogs.h` (lines 40–41)
and resolves manual-add output through `resolve_manual_add_output`
(lines 1316–1406): build `ExistingDownload` rows from `Store::rows()`
(native rows only; `dest_dir` from the row path, Source from the stored
`Referer:` header), `classify_duplicate` against the candidate
(folder + filename + URL, on-disk probe via `GetFileAttributesW`), and
only for `in_list_duplicate` show `ui_dialogs::show_duplicate_dialog`,
then `apply_duplicate_choice`: Cancel aborts the add (no row),
Numbered uses the suggested name through `unique_output` safety,
Overwrite `Store::remove`s every match and `DeleteFileW`s each match
path before `unique_output` re-guards the candidate name.
`none`/`on_disk_conflict` keep the existing silent `unique_output`
auto-numbering. Wired at `add_from_input` (non-Save-As branch, call at
line 4036, parent `app->window`; the Save-As branch keeps its
explicit-path exists warning) and `submit_link` (call at line 4157,
after threads/speed/queue/source validation so a destructive Overwrite
cannot precede a validation abort; parent is the Add URL dialog `hwnd`
so it — not just the main window — is disabled during the modal).
Deliberately **not** wired: `enqueue_capture` (line 4702, pipe thread —
needs the posted placeholder-row follow-up), the grabber
download-selected path (line 5531, still silent), and CLI paths.
Test interference: `test_native_window_controls_and_add_url` seeds a
queued `file` row in the download folder and `--ui-test` adds `/file`
again, which now correctly prompts (Python `_check_duplicate`
semantics) instead of silently producing `file (1)`; that test needs
updating to answer the dialog (or seed a non-clashing name) — the
wiring was not weakened for it. File Info (M1), Options (M3),
Scheduler (M4) and Queues (M5) dialogs remain unbuilt.

## Implementation status — Win32 windows for M3/M4/M5 (Task 6, not yet wired)

`native/ui_windows.h` (header-only, `namespace ui_windows`) now implements
the Options, Scheduler and Queues-manager windows on the same
custom-window modal pattern as `ui_dialogs.h` (register class once —
`MyDMNativeOptionsDialog`/`MyDMNativeSchedulerDialog`/
`MyDMNativeQueuesDialog` — parent disabled for the modal loop, `WM_QUIT`
consumed via `WM_DESTROY -> PostQuitMessage`, `IsDialogMessageW` pump,
`WM_CLOSE`/Esc = Cancel). It includes only `json.h`/`ui_parity.h`; there
is no Store/SQLite/network/registry dependency and no credential field
anywhere (Site Logins rows are URL/user only). **Not wired into
`native/main.cpp` yet** (no `#include "ui_windows.h"`, no call sites
changed); linking a TU that uses the tab/listview dialogs additionally
needs `-lcomctl32 -lgdi32 -lshell32` (folder browse) beyond the existing
`-lcomdlg32`. A TU including both `ui_dialogs.h` and `ui_windows.h`
compiles clean under `zig c++ -std=c++17 -Wall -Wextra -Werror`.

Tests: `tests/test_native_ui_windows.py` — 8 tests pass (zig harness,
exact function-pointer signatures for all three `show_*` entry points,
pure-helper scenarios only; no windows opened). Focused rerun
`tests.test_native_ui_windows tests.test_native_ui_parity
tests.test_native_ui_dialogs`: 27 tests OK.

### APIs (`namespace ui_windows`)

| Dialog | API | Python behaviour mirrored |
|---|---|---|
| Options (M3) | `show_options_dialog(HWND, const OptionsWindowInput&)` → `OptionsDialogResult{accepted, OptionsWindowInput values, ui_parity::OptionsResult validation}`. Pure helpers: `options_tab_names()` (exact 8), `options_values_from_input()`, `options_input_from_values()`, `collect_and_validate_options()`, `options_issues_text()`, `host_threads_to_text()`. OK refuses while numeric text is non-numeric (`"Connections and speed limit must be numbers."`, `dialogs.py:359`) or `validate_options` reports an error (empty download/temp folder, invalid proxy, bad categories JSON), showing the joined issue messages in the status line. | 8 tabs in order **General / File Types / Connection / Save To / Downloads / HTTP Proxy / Site Logins / Sounds** (`app/dialogs.py:84-91`, names at 111/137/153/171/194/216/230/250). Fields per tab: General — launch-on-startup, disabled clipboard + force/prevent keys (`113-133`); File Types — allowed extensions, excluded sites/URLs (`139-149`) plus the native categories-JSON editor (validated by `validate_categories_json` round-trip); Connection — threads, total speed KB/s, per-host `host=threads` lines (`155-167`, `_parse_hosts` 398-409) plus native max-concurrent, limiter toggle and per-job default speed (native extensions; Python Options has no per-job field); Save To — download/temp folders with browse, **"Remember the last folder used for each category"** (`remember_category`, `175,185,379` — present in Python, so included), server-file-date; Downloads — show-file-info, completion notification, show-queue-panel, ignore-last-modified, progress-view combo, manual UA (`196-212`) plus theme combo (appearance); HTTP Proxy — proxy URL (host[:port]), bypass (`218-226`; the Windows-settings reader button is registry access and is omitted — see gaps); Site Logins — URL/user ListView rows only (`231-246`); Sounds — completed/error `.wav` paths (`252-266`). |
| Scheduler (M4) | `show_scheduler_dialog(HWND, const SchedulerDialogInput&)` → `SchedulerDialogResult{accepted, queue_name, ScheduleInput, schedule_json, limit, retries, start_on_startup, sync_enabled, sync_interval, ordered_job_ids, reorder_job_ids, remove_from_queue_ids}`. Pure helpers: `build_schedule_json()` / `parse_schedule_json()`, `parse_hhmm`/`normalize_hhmm`, `parse_datetime_text`/`format_datetime_text` (`YYYY-MM-DD HH:MM` local epochs), `move_jobs_in_queue()` (section-aware), `reorderable_job_ids()`, `scheduler_queue_from_json()`. Save refuses with the Python messages (`Use HH:MM for the time.`, `Select at least one day.`, `The stop time must be after the start time.`); Up/Down and Remove-from-queue are buffered until Save (Cancel discards). | `SchedulerWindow` (`app/dialogs.py:628-1368`): queue selector, enable checkbox, One-time/Daily radios, once date+time with optional stop, daily time/stop-time with Mon..Sun checkboxes (`784-789`), start-on-startup and periodic-sync fields (`791-803`), Files-at-once + Retries (`815-823`), files ListView with section-pinned reorder (`_sections`/`_move` 1011-1039) and remove (`1152-1165`). `schedule_json` is EXACTLY the schema `schedule_active` parses (`native/main.cpp:3645-3697`): once `{enabled,mode,start_at,stop_at}` (`stop_at:0` = no stop), daily `{enabled,mode,time,stop_time,days}` (Monday=0), disabled `{enabled:false}`; Python's extra `start_on_startup`/`sync_interval`/`max_retries` schedule keys are returned as separate result fields instead (the native gate ignores them today). |
| Queues manager (M5) | `show_queues_manager_dialog(HWND, const QueuesManagerInput&)` → `QueuesManagerResult{accepted, queues (final rows incl. limit/retries), added_queues, renames, removals}` with `RemovedQueue{move_members_to_default}`. Pure helpers used by the dialog itself: `try_add_queue` / `try_rename_queue` / `try_remove_queue` / `try_set_queue_limit` / `try_set_queue_retries`, `can_rename_queue` / `can_remove_queue`, `queue_state_text`. Rename/Remove buttons disable on the Default row; inline Name/Limit/Retries edits drive New/Rename/Set-limit/Set-retries; the move-to-Default checkbox supplies the Yes/No choice. | `QueueDialog` (`app/dialogs.py:482-625`): Queue/Files/State/"At once" rows, New with 1..16 clamp and case-insensitive duplicate refusal (`552-573`), Rename (`575-595`), Remove with move-to-Main vs leave-paused (`597-614`), Apply limits over every row (`616-625`). **Default cannot be renamed or removed** (`dialogs.py:577,599-602`, Scheduler `_delete` `1183-1185`; store guards `core/state.py:391-394,420-421`, `core/downloader.py:1718,1740-1741`) but its limit/retries may be set. Retries have no Python QueueDialog column (Scheduler tab, 0..20); here they follow the native store bound 0..10 (`save_queue` clamp). |

### Exact `native/main.cpp` integration steps (current lines)

Prerequisite: add `#include "ui_windows.h"` beside the parity includes
(`native/main.cpp:40-41` area) and link `comctl32/gdi32/shell32` in
`native/build.ps1`. Class registration is lazy/static; no `wWinMain`
step is needed. All three dialogs must be called from the UI thread.

1. **M3 Options** — add an "Options…" item to the Downloads menu beside
   the existing queue/speed items (`native/main.cpp:5648-5654` menus,
   IDs at `1447-1450`): new IDs `ID_OPTIONS` (e.g. next free in that
   enum block — allocate fresh numbers, do not reuse the 136-200
   queue/cluster or the 140-179 per-queue range). Handler beside the
   `ID_THEME_DARK`/`ID_QUEUE_LIMIT` cases (`5953`, `6011`): build
   `OptionsWindowInput` from the startup load sites (`theme`, DL folder,
   `temp_dir`, `manual_user_agent`, `proxy_url/bypass` near `6545` /
   the `5994-6028`-era load block, `Store::setting`/`set_setting`);
   on `accepted`, persist `validation.normalized` via `set_setting`
   (threads, host_threads JSON rebuilt from the normalized map,
   categories JSON, proxy, UA, theme, progress view, show flags) plus
   the extended fields, then re-apply like Python `settings()`
   (`app/main.py:3309-3344`): `apply_theme`, `apply_proxy`, limiter,
   download/temp folder fields. Decide once whether
   `temp_dir_required` stays true (Python Options-OK) or false (native
   load semantics) — the dialog defaults to the Python rule.
   `per_job_default_speed_bytes`/`minimize_to_tray` need new setting
   keys if the caller wants them; they are carried but inert otherwise.
2. **M4 Scheduler** — replace the raw-JSON prompt at
   `ID_QUEUE_SCHEDULE` (`native/main.cpp:6046-6064`, which today parses
   the prompt text and calls `set_queue_schedule` `595`) with
   `show_scheduler_dialog` for the selected job's queue (or a new
   "Scheduler…" Downloads-menu item, ID free beside `1447-1450`, opening
   on the current queue). Build `SchedulerDialogInput` from
   `Store::queues()` (`496-520`: name/max_active/max_retries/running/
   schedule_json) via `scheduler_queue_from_json` plus job rows from
   `Store::rows()` filtered by queue. On accept: `set_queue_schedule`
   with `wide(result.schedule_json)`, `save_queue` for limit/retries,
   then the **new Store methods below** for reorder/remove.
3. **M5 Queues** — add "Queues…" beside the menus at `5648-5654` (new
   ID, e.g. `ID_QUEUES_MANAGER` in the same enum area), handler beside
   `ID_QUEUE_LIMIT` (`6011-6027`) / `ID_QUEUE_RETRIES` (`6028-6045`) /
   `ID_NEW_QUEUE` (`180`, auto-name behaviour near `5974`): feed
   `QueuesManagerInput` from `Store::queues()`; on accept apply
   `added_queues` (`save_queue`), `renames`, `removals`
   (`move_members_to_default` → move to `Default`, else unassign) and
   final limit/retries via the new Store methods below; refresh
   `app->queues` and the Queues sidebar/menu labels (`1813-1829`).
4. **New Store methods still needed in `main.cpp`** (Python equivalents
   in `core/state.py`/`core/downloader.py`): `reorder_jobs(queue, ids)`
   (`state.py:496-528` — validate the movable set exactly once,
   active pinned, errors last) and `remove_jobs_from_queue(ids)`
   (`state.py:466-476`) for the Scheduler result ids;
   `rename_queue(old,new)` (`downloader.py:1716-1732`) and
   `delete_queue(name, move_to)` (`state.py:409-437`) for the manager;
   `create_queue(name, limit)` already exists in effect via
   `save_queue` (`521-594`) and `set_queue_limit` via `save_queue` with
   `max_retries`. Pure decisions exist in `native/queue_parity.h`.

### Remaining gaps after this step

Not wired into `main.cpp` (by design this round); no live-window or
layout/focus testing (compile-verified only, like `ui_dialogs.h`).
Options deviations to close at wiring: HTTP Proxy has no "Get from
Windows settings" button (registry read, `dialogs.py:284-300`); Site
Logins cannot add/remove stored credentials (URL/user rows only — the
caller must preserve/reconcile existing login material by URL+user);
General clipboard/force/prevent controls are shown disabled exactly as
Python shows them, so their settings pass through untouched. Scheduler:
switching the queue selector reloads that queue's saved state and
discards unsaved edits (Python applies on switch when dirty,
`dialogs.py:893-903`); drag-and-drop reorder (`1042-1150`) and
Start/Stop-now buttons are not in this modal shape; buffered
reorder/remove only take effect on Save. Queues manager: removals take
the move choice from one checkbox instead of Python's per-queue
Yes/No/Cancel prompt, and file counts/state are caller-supplied
snapshots (no live refresh).

## 1:1 naming/visual pass (stage I, `native/main.cpp` only)

Built to `MyDMNative-stageI.exe` in a temp folder (never `native\out`).
Only `native/main.cpp` was edited this round; no control IDs or command
IDs changed. Four new IDs were *added* in the free 213-216 range
(`ID_SPEED_LIMITER_ON/OFF`, `ID_OPEN_WITH`, `ID_REMOVE_FROM_QUEUE`) plus
grabber Uncheck-all reusing the free dialog ID 408. Python conventions
found while auditing: ellipsis is the single character `…` (U+2026)
except where Python literally writes `...` (toolbar `Delete C...`,
`Start Qu...`, `Stop Qu...`, context `Open with...`); no menu label uses
`_` accelerators, and native menus do not either.

### Main menus (Python `app/main.py:1815-1944` `_make_menu`)

| Python item (line) | Native before | Native after |
|---|---|---|
| Tasks ▸ `Add new download…` (1836) | `Add new download...` | `Add new download…` (ID_ADD) |
| Tasks ▸ `Add batch download…` (1837), `Add batch download from clipboard` (1838), `Show drop target` (1840), Export/Import submenus (1842-1849) | absent | still absent — no batch/drop/export/import UI exists in native to wire to (gap) |
| Tasks ▸ `Run site grabber…` (1839) | `Run site grabber...` | `Run site grabber…` (ID_GRABBER) |
| Tasks ▸ `Exit` (1851) | `Exit` | unchanged |
| File ▸ `Download Now` (1853, enabled stopped/active) | `Download Now` | unchanged text; still always enabled (native menus are static, Python rebuilds per selection — gap) |
| File ▸ `Stop Download` (1854) then `Pause Download` (1855) | only `Pause Download` | both items, both ID_PAUSE (Python also binds both to `pause()`) |
| File ▸ `Remove` (1856) | `Remove` | unchanged |
| File ▸ `Redownload` (1857) | absent | absent — no redownload handler (gap) |
| File ▸ `Open file` / `Open folder` (1859-1860, enabled finished) | same texts | unchanged text; still always enabled (gap) |
| File ▸ `Properties…` (1861) | absent | absent — no Properties dialog/Row description (gap) |
| Downloads ▸ `Pause All` (1863) and `Stop All` (1865) — both call `stop_all()` (3055-3061) | `Pause selected` / `Stop all downloads` | `Pause All` and `Stop All`, both ID_STOP_ALL (Python's duplicate binding) |
| Downloads ▸ `Delete All Completed` (1867) | same | unchanged (ID_CLEAR_COMPLETED) |
| Downloads ▸ `Find (Ctrl-F)` (1869) | same | unchanged; `Find Next (F3)` (1870) omitted — native Find is a live filter box, no next-match handler (gap) |
| Downloads ▸ `Scheduler…` (1872), `Queues…` (1873) | absent as items | still absent — Scheduler/Queues windows not built in `main.cpp` (gap; headers exist, unwired) |
| Downloads ▸ `Start queue`/`Stop queue` per-queue cascades (1874-1879) | single items | single items, exact captions (per-queue dropdowns are a gap); the queue-toggle list lives on under the native `Queues` submenu |
| Downloads ▸ `Speed Limiter` ▸ `Turn on` / `Turn off` / sep / `Settings…` (1880-1884) | flat speed items | submenu `Speed Limiter` with `Turn on`/`Turn off` wired to the stored `speed_limiter_on` flag + `RateLimiter::set_global` (mirrors `_speed_limiter`, 3771-3775), then the existing prompts `Global speed limit…`, `Speed limit for selected…`, `Per-server connection limits…` (was `Per-host…`); `Settings…` omitted (Options window not built) |
| Downloads ▸ `Options…` (1886) | absent | absent — Options window not built (gap) |
| View ▸ `Light mode` checkbutton (1889-1891, checked = light) | `Dark theme` (inverted) | `Light mode`, checked = light; ID_THEME_DARK handler unchanged |
| View ▸ `Show/Hide categories` (1893), `Arrange files` (1895-1912), `Toolbar` (1913-1919), `Customize columns…` (1920), `Categories…` (1921), `Details` (1922), `Font` (1924-1926), `Language: English` disabled (1927) | absent | absent (gaps; see below). Native-only `Columns` submenu kept after the Python separator |
| Help ▸ 9 items (1929-1940) | single `About this preview` | single `About MyDM` (ID_HELP); the other Help items are omitted (gap) |
| Registration ▸ `About this build` (1942), `No registration is required for MyDM` disabled (1943) | same | unchanged, exact |

Native-only Downloads items retained after the Python-aligned block
(documented extras, handlers unchanged): `Completion notifications`
(checked), `Concurrent downloads` submenu, `Queues` submenu
(`New queue…`, `Set limit/retries/schedule for selected job's queue…`,
then per-queue toggles displaying the Default queue as `Main`, matching
Python's sidebar/toolbar display at 1629/1988). Their ellipsis became
`…`. Top-level order `Tasks/File/Downloads/View/Help/Registration`
(1685 vs native) was already identical.

### Toolbar, sidebar, columns, status bar

| Area | Python | Native after |
|---|---|---|
| Toolbar captions (76-90) | `Add URL`, `Resume`, `Stop`, `Stop All`, `Delete`, `Delete C...`, `Options`, `Scheduler`, `Start Qu...`, `Stop Qu...`, `Grabber`, `Tell a Friend`; separators before Options/Start Qu.../Grabber | existing 9 buttons renamed to the exact Python captions (`+  Add URL`→`Add URL`, `Stop all`→`Stop All`, `Start queue`→`Start Qu...`, `Stop queue`→`Stop Qu...`); Options/Scheduler/Tell a Friend buttons omitted — no handlers/windows to wire them to (gap) |
| Sidebar heading (1710) | `Categories` | unchanged |
| Sidebar nodes (1724-1734) | `All Downloads` (children Compressed/Documents/Music/Programs/Video), `Unfinished`, `Finished`, `Grabber projects`, `Queues` | `All downloads`→`All Downloads`; other names already exact. `Media` (merged Music+Video), `Other`, and the `File types` group label remain (documented divergence); no Grabber-projects/Queues nodes (gap — they need selection/context behaviour, not just labels) |
| List columns (66-72) | `File Name`, `Size`, `Status`, `Time left`, `Transfer rate`, `Last Try Date`, `Description` | `File name`→`File Name`, `Rate`→`Transfer rate` (column + View▸Columns check item, was `Rate`); native-only `Progress`/`Downloaded`/`Source`/`Category` kept (schema has no date/description fields — gap) |
| Status bar (1802) | initial `Ready` | initial static text `Native preview`→`Ready`; the persistent summary format (`view | shown | activity | Queue running/stopped | Preview only - installed MyDM unchanged`) is a deliberate native difference — Python's status line is a transient action message (`Added N download(s)` etc.) |
| Details pane (1793-1800) | toggleable `Details` LabelFrame, hidden by default (`show_details` default False, 146) | always-visible read-only details EDIT kept (deliberate; hiding it would leave a blank strip since layout reserves the space) |
| Search box | none (Find is a modal dialog, Ctrl-F/F3) | native-only `Find:` live filter kept |
| Window title (1155) | `MyDM Beta` | `MyDM Native Preview — 1.0.2 Beta (experimental)`→`MyDM Beta` (class name unchanged, tests find by class) |
| Tray tip / menu (`app/tray.py:116-118,167`) | tip `MyDM Beta`; `Restore` / sep / `Exit` | tip aligned to `MyDM Beta`; menu already exact |

### Task context menu (Python `app/main.py:2344-2392`)

Before: `Open file`, `Open folder`, sep, `Stop`, `Resume`,
`Remove entry (keep files)`, `Speed limit...`, `Assign to queue`▸.
After, in Python order: `Open` (was `Open file`), `Open with...`
(new, real `SHOpenWithDialog` handler mirroring
`app/windows_icons.py:49-64`, greyed unless completed), `Open folder`
(now greyed unless completed, as Python), sep, conditional
`Resume Download` / `Stop Download` (Python shows exactly one, by
status), `Remove` (was `Remove entry (keep files)`), sep,
`Add to queue`▸ and `Move to queue`▸ (two identical cascades with the
`✓ <queue>` current-queue prefix, greyed for legacy/completed as in
Python), `Remove from queue` (new, assigns `Default`; native treats
empty queue as Default — handler beside the assign handler), sep,
then the native-only `Speed limit…` kept last. Omitted (gaps, no
native handler): `Move/Rename (Ctrl-M)`, `Redownload`,
`Refresh download address`, `On Double click`▸, `Properties`.
Queue sidebar context menu (Python 2040-2078: `Start queue` /
`Stop queue` / sep / `Open Scheduler…` / `Remove queue…`, and the
project menu `Open project…` / `Delete project…`) has no native
counterpart because the sidebar has no queue/project nodes (gap).

### Dialogs owned by `main.cpp`

| Dialog | Python | Native after |
|---|---|---|
| Add URL (195-329) | title `Add URL`; `URL:`, `File name (optional):`, preview `Size: —`, `Captured from (source page, for link refresh):`, `Threads:`, `Queue:`, `Speed limit (KB/s):`, buttons `Add`/`Cancel`; bad URL error title `MyDM`, text `Enter a http:// or https:// URL.` (313) | labels/buttons already exact; preview initial text→`Size: —` (probe still shows `Type: … Size: …`, which the UI test asserts); both bad-URL errors aligned to Python text/title (was `Enter a valid HTTP or HTTPS URL.` / `MyDM Native`). Threads/speed validation message kept (Python silently defaults to 8/0 at 318-319 — deliberate native difference). Save-as chooser title `Save download as`→`Save As` |
| Prompt dialogs (no Python standalone; equivalents in Options/Scheduler/Queues) | `Speed limit total (KB/s, 0 = unlimited):` (`dialogs.py:161`), `Files at once:` (508, 815), `Retries:` (820), `Per-server connection limits (host=threads, one per line):` (163) | default prompt caption/title→`Speed limit total (KB/s, 0 = unlimited):` / `Speed Limiter` (was `Speed limit (KB/s, 0 = unlimited):` / `Speed limit`); per-job caption `Speed limit (KB/s, 0 = unlimited):`; host prompt caption→`Per-server connection limits (host=threads, JSON), e.g. {"slow.test": 2}:`, title `Options` (JSON instead of one-per-line is a documented format difference); queue-limit prompt (previously showing the *speed* caption/title) → `Files at once:` / `Queues`; queue-retries prompt → `Retries:` / `Scheduler`; queue-schedule prompt title `Queue schedule`→`Scheduler` (caption kept, JSON editing is native-only until the Scheduler window is wired) |
| Duplicate (`Download already exists`, 518-553) | title, headline, `Name:`/`Size:`/`Source:`, buttons `Cancel` / `Use numbered name` / `Overwrite` | lives in `native/ui_dialogs.h` (**not edited this round**): title/headline/`Cancel`/`Overwrite` already match; button reads `Save with numbered name` (ui_dialogs.h:432) vs Python `Use numbered name` (main.py:542) — reported, needs a header edit by its owner |
| File Info (`Download File Info`, 332-515) | `URL`, `Category`, `Queue`, `Save As` + `...`, `Remember this path for “X” category`, `Description`, `Download Later` / `Start Download` / `Cancel` | lives in `native/ui_dialogs.h` (**not edited**): reported differences — `File name` vs `Save As`, `Browse...` vs `...`, extra `Destination`/`Size` labels, missing path-hint entry |
| Grabber (`Site grabber`, dialogs.py:1586-1666) | title `Site grabber`; `Project:`, `Start page:`, `Scan`/`Stop`, `Page levels:`, `Max files:`, `Check all`/`Uncheck all`, `Save project`, columns `Use/File/Type/Category/Found on`, `Add selected`, `Cancel` | title `MyDM Grabber`→`Site grabber`; `Page URL:`→`Start page:`; `Depth (0-2):`→`Page levels:`; `Select all`→`Check all` plus new `Uncheck all` button (ID 408, unchecks all); `Download selected`→`Add selected`; `Close`→`Cancel`; column `Source page`→`Found on`; error→(`Site grabber`, `Enter a http(s) page URL.`). Still missing (gaps): Project field + Save project, Max files field, Stop button, progress line, `Use`/`Category` columns (`Title` column is a native extra) |
| Completion popup (678-767) | title/heading `Download complete`, `{size}   ·   {category}`, `Open file`/`Open folder`/`Verify checksum`/`Don't show again` | title/buttons already exact; size line now appends `   ·   ` + category (`view_name(file_view(...))` — Media/Other names differ from Python categories, noted); tray-balloon title `MyDM Native Preview`→`MyDM` (Python has no balloon; title now APP_NAME) |
| Remove confirm (3090-3127) | title `Remove downloads`, `Remove N selected download(s) from the list?`, `Completely remove downloads` checkbox, Yes/No | title→`Remove downloads`, body first line→`Remove 1 selected download(s) from the list?`; files-kept sentence kept (native remove never recycles — gap); buttons remain the OS Yes/No MessageBox |
| About (3944-3952; `app/version.py:15-16`) | title `MyDM`, body `MyDM\n\nIDM-style segmented downloader…\n\nVersion: 1.0.2 (beta)\nIPC: …\nDownloads: …` | menu item `About this preview`→`About MyDM`; dialog title→`MyDM`, body now the Python wording with `Version: 1.0.2 (beta, native preview)` and the real download folder; IPC line omitted (no native equivalent) and a preview disclaimer appended (deliberate) |
| Folder chooser (orphan ID_DOWNLOAD_FOLDER handler) | Options Save To `Browse…` (dialogs.py:180,184) | browse title→`Browse For Folder` (OS default wording); still no menu reaches it until Options is wired (gap) |
| MessageBox titles generally | Python uses `MyDM` (APP_NAME) or the dialog's own title | all `L"MyDM Native"` MessageBox titles in `main.cpp`→`L"MyDM"` (9 sites) |
| Fonts (`_style`, 1363-1401) | Tahoma 8pt default; bold/title variants same family | new `ui_font()` helper creates Tahoma at 8pt (DPI-scaled, bold variant) and replaces `DEFAULT_GUI_FONT`/`SYSTEM_FONT` in the main window, completion popup, Add URL dialog (which set no font before), prompts, and grabber |

Visual notes: the existing dark/light palettes already match
`app/theme.py` BG/ROW_BG/FG (#222222/#252525/#eeeeee dark,
#f8f8f8/#ffffff/#1e1e1e light) and `apply_theme` + DWM dark titlebar
behaviour is unchanged. Win32 limits kept deliberately: system menu
colours (Python paints menus `TOOLBAR_BG`/`HOVER_BG`), system button
faces (Python flat `TButton` in TOOLBAR_BG), no toolbar icons (Python
draws 30px glyphs with captions; native buttons are text-only), and no
pixel-matching of Tk layout.

### Verification (stage I)

Build: `powershell -NoProfile -ExecutionPolicy Bypass -File
native\build.ps1 -OutputPath C:\Users\Muko\AppData\Local\Temp\opencode\MyDMNative-stageI.exe`
— built, persistence smoke test passed. (First attempt failed on
`CLEANTYPE_QUALITY`/`OPENASINFOW` not existing in the zig/MinGW
headers; fixed with `DEFAULT_QUALITY` and a runtime-resolved
`SHOpenWithDialog` with a locally declared struct.)

Focused UI tests with `MYDM_NATIVE_TEST_EXE=…stageI…` — all pass:
`test_native_window_controls_and_add_url`,
`test_add_link_dialog_resolves_name_type_size_and_allows_override`,
`test_grabber_scans_pages_and_queues_selected_files`,
`test_queues_limit_concurrency_and_can_be_stopped`,
`test_queue_schedule_gates_start_until_due`,
`test_enter_in_url_box_starts_download`,
`test_queued_jobs_download_concurrently`,
`test_queued_job_waits_for_explicit_start_after_restart`,
`test_window_geometry_survives_restart` (9 tests OK).

A runtime text sweep (separate `--ui-test` instance, menus walked
with `GetMenuItemInfoW`) confirmed: window title `MyDM Beta`, toolbar
captions, every main-menu/submenu string above, grabber title and
all five grabber button captions.

### Remaining gaps (naming/visual)

Dialogs not yet built in native `main.cpp`: File Info prompt (the
`ui_dialogs.h` version is built but not wired into the capture flow
from `main.cpp`), Options (8 tabs), Scheduler window, Queues manager
window, Batch download, Drop target, File Properties, Download
progress dialog, Customize columns/Toolbar/Font/Category dialogs, and
the Help/* topics. Missing menu/toolbar entries that need those
windows or handlers: Tasks batch/clipboard/drop-target/export/import,
File Redownload/Properties…, Downloads Scheduler…/Queues…/Options…/
Find Next/per-queue Start/Stop cascades, View categories/arrange/
toolbar/details/font/language items, toolbar Options/Scheduler/Tell
a Friend buttons, sidebar Grabber-projects/Queues nodes and their
context menus, `Last Try Date`/`Description` columns, dynamic
menu enabled states (Python rebuilds menus per selection; native
menus are built once), and the `ui_dialogs.h` string fixes reported
above (duplicate button `Use numbered name`; File Info `Save As` /
`...` labels).

Explicitly **not** wired by this pass (unchanged from before):
the updater service (`native/updater_service.h` / `update_parity.h`),
the download redirect helper (`native/download_redirect.h`), and the
pinning experiment (`native/pinning_experiment.cpp` /
`capture_parity.h` pinning) remain unwired prepared modules — no
menu, handler, or call site was added for them.

## Implementation status — core wiring (stage K, `native/main.cpp` only)

Built to `MyDMNative-stageK.exe` in a temp folder (never `native\out`).
Only `native/main.cpp` was edited against the prepared headers, plus
the minimal `-lsecur32 -lcrypt32` link addition in `native/build.ps1`
(required by `pinned_probe.h` once actually called; `comctl32` etc. were
already linked) and three stale-expectation updates in
`tests/test_native.py` (sync policy, fileInfo persistence — see below).

1. **Schema/Row.** `capture_prompt_service::column_migrations`
   (description/source_url/category/created_at) plus a `prompt_kind`
   column are applied additively in `Store` (probe-then-ALTER, same
   loop as `queue_persistence`); `Row` gained
   description/source_url/category (`'General'`)/created_at (`0` =
   unknown for legacy rows)/prompt_kind, and every SELECT
   (`rows()`/`find()`), INSERT (`add()`/`add_capture()`) and the new
   `set_job_info()` UPDATE path carry them. Existing DBs migrate in
   place; legacy rows keep the ALTER defaults.
2. **Download redirects** (`download_redirect.h` splice).
   `try_segmented` declares one `ResetBarrier` before spawning workers
   and passes it into `transfer_segment`; per attempt the generation is
   captured BEFORE reloading segment+row state; the reset callback runs
   only quiesced in the order truncate/re-extend → `db.reset_segments`
   → validator/total → `part.current = part.start`; on
   `was_reset_aborted` the worker reloads state first and only then
   checkpoints the reloaded offset (never the stale one), retrying
   without counting the attempt and without long backoff.
   `run_download_once` uses `fetch_for_single_stream` with its own
   barrier. The signed-MP4 503 behavior is preserved (raw Retry-After
   feeds the existing `retry_delay` backoff). One guard was needed to
   keep stage-J semantics: a non-redirect restart-zero whose live
   206 carries no validator refuses the reset BEFORE truncating
   (`reset_restart_allowed`), so an unverifiable partial is preserved
   and fails instead of being silently restarted; a 200 (range ignored)
   or a changed live validator still restarts. Segment completion now
   checkpoints the final offset after flush, as the old read loop did.
3. **Pinned capture probes** (`pinned_probe.h`). `http_fetch_text`
   (whose only callers are `probe_size`, `streamSizes` and the probe
   action) now resolves once per hop (`resolve_host_addresses`),
   validates EVERY address via `capture_parity::plan_connect`, and
   dials the validated IP with the original hostname as SNI/Host via
   `pinned_get_plan`; redirect hops are re-resolved, re-validated
   (`validate_redirect_target`, incl. downgrade) and re-pinned on the
   validated answer set. Certificate failures fail closed (distinct
   `cert_*` outcomes, never a fallback transport). A configured proxy
   (`proxy_url` setting) refuses the pinned probe path explicitly;
   non-capture paths keep WinHTTP + `apply_proxy`.
   `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS=1` still pins to the resolved
   loopback literal for tests.
4. **File Info end-to-end.** The host `fileInfo` action normalizes the
   full capture (`normalize_capture` now surfaces
   source_url/description/category/file_size), decides via
   `decide_capture_prompt`, and commits an `awaiting`
   (`prompt_kind='file_info'`) placeholder BEFORE acking — the ack
   never blocks on a dialog. The GUI polls `awaiting_prompt_rows()` on
   its timer / `WM_UPDATED`, posts to the local
   `capture_prompt_service::PromptRequestQueue`, probes the size, and
   shows `ui_dialogs::show_file_info_dialog` on the UI thread:
   start queues + starts only that job (`request_start` override),
   later persists paused, cancel deletes the placeholder, and
   remember-checked persists `category_paths`. `sync` returns the real
   policy (`enabled` = persisted `show_file_info`, allowed/blocked
   lists from settings, same JSON shape) instead of hardcoded
   `enabled:false`; `show_file_info`/`show_queue_panel` settings are
   loaded/saved through `capture_prompt_service` encode/decode.
5. **Duplicate dialog, remaining paths.** Grabber download-selected
   (UI thread, grabber window as modal parent) and the File Info
   start/later resolution (placeholder excluded, its reservation and
   `.part` paths passed as `extra_taken_paths`) both go through
   `resolve_manual_add_output`; `unique_output` `.part`/`path_in_use`
   safety is kept for every handed-out name (the placeholder's own
   reserved path may be returned to itself).
6. **Options/Scheduler/Queues** (`ui_windows.h`). Downloads menu gained
   Scheduler…/Queues…/Options… in Python order, and the toolbar gained
   Options/Scheduler buttons in Python `TOOLBAR_ACTIONS` order/captions
   (widths compressed so all eleven fit; minimum track size unchanged).
   Handlers run on the UI thread: Options builds
   `OptionsWindowInput` from settings, persists
   `validate_options`' normalized output plus extended fields (site
   login objects preserved by URL/user), and re-applies proxy/
   limiter/theme/folders/threads like Python `settings()`; Scheduler
   replaces the raw-JSON prompt (limit/retries merged back, extra
   start-on-startup/sync keys preserved in the schedule JSON); Queues
   manager applies removals/renames/additions/limits through the new
   Store methods `rename_queue`, `delete_queue(name, move_to)`,
   `reorder_jobs(queue, ids)` (validates the movable set exactly once,
   active rows pinned, errors last) and `remove_jobs_from_queue(ids)`.
7. **Task-7 subset wired:** Find Next (F3) cycling the find term,
   Redownload (File + context), manual Refresh-address (prompt for the
   source page when missing, then a worker-thread
   `refresh_expired_link`), Move/Rename (Ctrl-M, incl. relinking a
   completed file whose path went missing), multi-select list with
   Delete/Return/Ctrl-A/Esc/Ctrl-M keys and multi-row Remove/queue
   assignment, and the persisted `double_click_action` setting with its
   On Double click submenu (Properties shows a summary dialog).
   **Deferred:** Batch download dialog + clipboard variant,
   Export/Import jobs, drop-target mini-window, the full
   FilePropertiesDialog and progress dialogs — no dead menu items were
   added for these.

### Verification (stage K)

Build: `powershell -ExecutionPolicy Bypass -File native\build.ps1
-OutputPath C:\Users\Muko\AppData\Local\Temp\opencode\MyDMNative-stageK.exe`
— built, persistence smoke test passed (2 pre-existing
`pinned_probe.h` writable-string warnings only).

Focused: `test_native_host_probe_fileinfo_and_stream_sizes`,
`test_opt_in_native_host_persists_before_acknowledging`,
`test_native_host_actions_and_capture_aliases` OK;
`tests.test_native` 35 tests OK. Full suite
(`python -m unittest discover -s tests -p 'test_*.py'` with
`MYDM_NATIVE_TEST_EXE` set to the stageK exe): 532 tests, 1 failure —
`test_spike_doc_covers_all_options_and_current_sites`, which derives
`WinHttpConnect` line numbers from `main.cpp` dynamically; fixed by
appending the stage-K wiring note with current lines to
`native/CAPTURE_PINNING_SPIKE.md` (see that file). Test edits in
`tests/test_native.py` (legitimate behavior changes only):
`sync` enabled expectations (2) and the fileInfo
`download_persisted` expectation (1).

Integration notes for the next `main.cpp` wave: Batch/Export/Import,
the drop target, the full Properties/progress dialogs, and the
remaining single-select commands (Resume/Pause/Speed still act on the
first selected row) are the open items; `Row` already carries
description/source_url/category/created_at for a real
FilePropertiesDialog, and `set_job_info`/`awaiting_prompt_rows` are the
extension points used by the File Info poll.


## Implementation status - stage L wiring (ui_dialogs2, grabber projects, remux, migration, updater)

Stage L wired the wave-1 prepared headers into `native/main.cpp`
(+ `native/build.ps1`). New command IDs start at 240 (217-228 were taken
in stage K); WM_APP offsets +22 (grabber status), +30/+31 (updater
phases) were added, leaving +26 free.

1. **ui_dialogs2 dialogs**: Tasks > Add batch download... and ...from
   clipboard (clipboard prefill), Show drop target (modeless; submitted
   URLs harvested on the timer tick), Export/Import submenus (text + MyDM
   JSON via OPENFILENAMEW; import through `resolve_import_entry` + the
   duplicate-checked add loop), File > Properties... and the context-menu
   Properties now open the real FilePropertiesDialog (description
   persisted on close via `set_job_info`, Move performs the move/rename +
   Store update, source click opens the browser; legacy rows read-only),
   per-job progress windows fed per refresh tick from Row + `Store`
   segments + sample rate/ETA (Pause/Cancel callbacks to the existing
   pause/request-start ops; auto-open follows `progress_view`
   normal/minimized/none; File > Progress... opens explicitly, also
   respecting `none`), Customize columns (seeds/persists
   `column_order`/`hidden_columns`/`column_widths`/`column_visible` and
   re-applies the ListView header order/widths), Toolbar customization
   plus the Large/Small/Default size trio (persists `toolbar_buttons`/
   `toolbar_order`/`toolbar_scale`, rebuilds button layout), View >
   Categories... editor (name picked through the existing prompt,
   persisted through the Python-dict -> native-array conversion in
   `category_parity.h`), full Help topic submenu via `show_help_topic`
   (About via `make_about_topic` with real folder/channel facts), and the
   Font chooser/reset (persists the Python `ui_font` JSON, applies an
   HFONT to the main window's children; dialogs created afterwards pick
   it up through `ui_font()`).
2. **Grabber projects**: `grabber_projects_v1` setting via
   `ProjectStoreCallbacks`; sidebar `Grabber projects` group (lParam -2,
   children 100000+index, refreshed after save/delete, opens the grabber
   prefilled); grabber window gained Stop (cancels the scan token +
   atomic), Max files edit (default 200 through `make_scan_plan`),
   Project edit + Save/Delete project buttons, progress STATIC with the
   header's exact progress strings, and Use/File/Type/Category/Found-on
   columns from `display_row()`; the scan thread runs through
   `ScanPlan`/`ScanAccumulator` (Python 200-page/120s caps), Add-selected
   goes through `candidates_for_add` + the existing duplicate flow, and a
   named project auto-saves on add.
3. **Remux**: `remux.h` included beside `media_parity.h`;
   `refuse_if_drm` right after the manifest fetch; after the merged file
   is closed/sized and before `db.update_path`, ffmpeg is resolved via
   the `ffmpeg_path` setting or `SearchPathW(L"ffmpeg.exe")`, executed
   as an argv array (`join_command_line`, no shell) polled in 100 ms
   slices honoring the job stop flag until `plan.timeout_ms`, and
   classified with `classify_remux_result` (remuxed: .ts deleted, new
   path/size adopted; keep-original: partial output deleted, .ts kept,
   job completes, paused if stop fired).
4. **Python migration CLI**: hidden
   `--migrate-python-config <config.json> [--python-downloads <db>]
   [--dry-run]` in `wWinMain`; read-only Python rows via the SQL shim,
   new Store sink methods (`existing_identity_keys`/`existing_paths`/
   `insert_queue_ignore`/`insert_migrated_job` with the extended INSERT
   and the done>0 partial-length check, `python_source_id` identity
   column), one transaction for settings+queues+jobs (dry-run computed
   through `apply_migration_plan` against a seeded sink model), counts +
   warnings printed (never secret values), non-zero exit on `!ok`.
5. **Updater**: `build.ps1` links `-lwintrust -lwinmm` (existing
   `-lsecur32/-lcrypt32` kept, no duplicates) and compiles
   `MyDMDetachedUpdater.exe` beside the output exe. Help > Check for
   updates... runs phase A (feed fetch only, on a worker thread) -> offer
   dialog (Install/Later/Skip this version; up-to-date info) BEFORE any
   download -> phase C `run_update_check` (stage, verify, extract,
   exe+DB backups; stops at `app_not_exited` while the app runs) ->
   elevated `ShellExecuteExW runas` launch of the detached updater
   (`--pid/--staged/--target/--backup-exe/--backup-db/--health-db` plus
   `--sha256/--target-db/--payload`), then the app exits. Config comes
   from settings (`update_feed`, `update_channel`, `skipped_version`,
   `last_update_check`; `auto_check_updates` triggers one check on the
   first timer tick); `payload_exe_basename="MyDM.exe"`,
   `allow_nonzip_stub_package_for_tests=false`, signature callback null.
   If the detached helper is missing beside the exe, the failure is
   reported honestly (staged+backed up, install deferred) - never faked.
   The `com.mydm.host` registration and the installed Beta are untouched.
6. **Capture/downloads honesty + multi-row**: downloads remain WinHTTP by
   hostname (`download_redirect.h`); this is documented in README.
   Python `resume()`/`pause()` act on the single `_selected_task()`
   (app/main.py:2845,3048-3054) and the native per-job speed-limit dialog
   is single-row, so Resume/Pause/Speed-limit keep single-row semantics
   (checked against Python; not extended to `selected_ids()`).
7. **Sounds/checksum + credentials**: `sounds_checksum.h` wired -
   completion/error sounds on status transitions
   (`handle_status_transition`, wave-1 keys first, `sounds` JSON
   fallback), SHA-256 `checksum_result` stamped at finalize
   (segmented, single-stream, media), and the completion popup's
   display-only Verify checksum button (shown only when a stamp exists;
   shows `checksum_verified_text`, no recompute). `credential_store.h`
   wired - Options Site Logins carries DPAPI entries in `site_logins_v1`
   (existing rows keep blobs; new rows prompt for a masked password ->
   `add_login`), loaded into `App::site_logins` and injected via
   `apply_to_headers` after replayed capture headers in the
   segmented/single-stream/media-fetch paths (the segment probe has no
   App context and does not inject).

### Verification (stage L)

Build: `powershell -ExecutionPolicy Bypass -File native\build.ps1
-OutputPath C:\Users\Muko\AppData\Local\Temp\opencode\MyDMNative-stageL.exe`
- built (main + `MyDMDetachedUpdater.exe` beside it), persistence smoke
test passed. Migration CLI smoke-checked manually (dry-run purity +
idempotent re-apply against a fixture Python DB).

Focused suites (with `MYDM_NATIVE_TEST_EXE` = stageL exe):
ui_dialogs2 14 OK, grabber_projects 7 OK, media_remux 4 OK,
python_migration 10 OK, update_* 76 OK, sounds_checksum 9 OK,
credential_store 13 OK, test_native 35 OK. Full suite
(`discover -s tests -p 'test_*.py'` with `MYDM_NATIVE_TEST_EXE` set to
the stageL exe): 554 tests, OK (after refreshing the spike-doc connect
line refs by grep, the WM_APP offset inventory, and the parity-gate
expected-blocker set for the newly wired remux gate).
`parity_gate.py` verdict at stage L was BLOCKED (the capture pinning,
redirect and updater text-marker heuristics were subsequently updated
to recognize the stage-K/L APIs; only `ui_parity` remains blocking).
The remux gate flipped to WIRED in stage L.

## Stage M — review of `mydm_win32_c_dual_theme_implementation_guide.md`

The attached guide is a design reference, **not drop-in code**: it says
its input `main.cpp` was truncated, assumes `App` fields and a `WndProc`
name that differ from the live program, and refers to
`mydm_original_preview.html` (not present in this workspace). Checked
its colors against the authoritative live `app/theme.py`: all 13
dark/light palette values match.

Integrated into the separate preview in `native/main.cpp`:

- Full `Palette` and `App::ThemeBrushes` (cached background/header/row/
  toolbar/edge brushes, cleared on theme changes, destroyed with App).
  Main-window `WM_CTLCOLOR*` distinguishes edit surfaces and muted
  status/search labels; Add URL, Grabber and completion windows use
  the same canvas/control-color helpers.
- ListView rows receive `NM_CUSTOMDRAW` alternating row colors and
  explicit selected colors; header custom draw uses flat toolbar/hover
  colors, edge separators and bold Tahoma, with a sort-indicator glyph
  when the header item requests one. TreeView background/text/line
  colors follow the palette.
- Main and currently open modeless popup titlebars are re-themed on
  toggle, and newly created Add URL/Grabber/completion windows apply
  it on creation. `SetWindowTheme` is applied to the main ListView,
  TreeView and header, and to matching popup child common controls
  (`-luxtheme` linked). Unsupported OS-specific dark scrollbar/style
  names are best-effort, never a claim of guaranteed dark system chrome.
  Light-mode checkbox semantics remain the live Python ones.

**Still visual QA, not implementation parity:** the guide's icon
section only supplies colors and illustrative shape coordinates; it
does not supply all twelve glyph paths or a Win32 renderer. The native
toolbar is still primarily text-only, unlike Python's icon buttons.
System menus/buttons and header focus/sort affordances, modal windows
from `ui_dialogs.h`/`ui_windows.h`/`ui_dialogs2.h`, DPI/high-contrast
  behavior, and pixel-level comparison across Windows versions still
  need explicit review. Do not copy the guide's untested
  `DarkMode_Explorer` promise as a guarantee.

Verification: built `MyDMNative-stageM.exe` in the approved temp folder
(persistence smoke passed); 24 focused UI/dialog tests passed, including
the live ListView/TreeView dark-to-light background check. Full suite
with `MYDM_NATIVE_TEST_EXE` set to stageM: **554 tests, OK**.

## Stage N — reference `mydm_win32_c_native_dual_theme_application.cpp`

The later attached source in Downloads supplies concrete 48×48 GDI+
glyph paths for all twelve Python toolbar actions. It is a self-contained
mock with hard-coded sample downloads, different window state and command
IDs; **none** of its mock data or download behavior belongs in the native
preview. `native/toolbar_icons_gdi.h` ports the drawing paths and the
dark/light `app/theme.py` icon colors. `main.cpp` uses owner-drawn buttons
with existing command IDs, icon above caption, hover/pressed/disabled/
focus state, and adds the previously omitted Tell a Friend action.
Toolbar widths shrink to the available client width without changing
the user's stored size setting; search/tree/list are placed below the
taller toolbar. `build.ps1` links `gdiplus`.

This is a visual *approximation* of the live Python toolbar. The
standalone source's simplified shapes are not a pixel-perfect
substitute for the Pillow renderer and do not implement Python's queue
picker strip. Window-by-window dark/light comparison, toolbar layout at
different DPI and sizes, and modal/system-control inspection remain open.

Verification to date: stageN preview built with persistence smoke; 24
focused UI/dialog tests passed. Initial full run had 554 tests with one
documentation-reference failure (current `WinHttpConnect` line numbers
since corrected in `CAPTURE_PINNING_SPIKE.md`) and one 12-second UI-exit
timeout. Both affected tests passed when rerun in isolation; subsequent
full suite rerun with `MYDM_NATIVE_TEST_EXE=MyDMNative-stageN.exe`:
**554 tests, OK**. No installed app or Python jobs were modified.
