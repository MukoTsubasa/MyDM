# Native UI parity - open items

**Status: deferred at the owner's request.** The owner will test the UI
personally. This file is the open-items list, not evidence of achieved parity
and not a release sign-off.

Current engine status lives in [`PARITY_STATUS.md`](PARITY_STATUS.md); the
replacement-gate inventory is [`PARITY_GATE.md`](PARITY_GATE.md), retained as
history. The packaged browser extension and native-host contract are owned by
[`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md). Check every item below against
the live Python UI and the current native build before closing it.

## Evidence and sign-off

- [ ] Side-by-side visual comparison with the live Python UI at 100%, 125% and
      150% DPI. Only 96 and 120 DPI have been measured; 150% has not.
- [ ] Live monitor-crossing check (100 -> 125 -> 150 -> back) for the main
      window, toolbar queue pickers and the secondary dialogs.
- [ ] Keyboard, accessibility and screen-reader review.
- [ ] High-contrast and non-default Windows theme behaviour.
- [ ] Window geometry: native persists the outer rectangle while Python's
      `window_geometry` is client geometry, so minimum/default sizes only
      approximately correspond.

## Theme

- [ ] OS-drawn surfaces still differ: tabs, combo boxes, check/radio
      indicators, scrollbars, system menus and button faces.
- [ ] Header focus/sort affordances and disabled states across both themes.
- [ ] DWM titlebar and dark-mode behaviour on all supported Windows versions.
- [ ] No pixel-level comparison has been accepted for either theme.

## Main window

- [ ] Pinned-column layout: File Name pinned left with a right-edge grip and
      Description pinned right with a left-edge grip, middle columns scrolling
      independently. The native build uses one ListView and migrates the old
      pinned widths into ordinary column widths; the pin behaviour itself is
      not implemented.
- [ ] Min/max/default window sizes and body band positions at each DPI.
- [ ] Details-pane toggle, completion popup, tray balloon and notification
      suppression wording.
- [ ] Status-bar content and dynamic state against Python.
- [ ] Sounds and the display-only checksum button.

## Menu, toolbar and queue controls

- [ ] Full dynamic enabled/checked/radio inventory for all six menus, row,
      sidebar and tray context menus, and every job status.
- [ ] Per-queue Start/Stop split buttons and picker menus: geometry and
      disabled states at 125%/150% DPI.
- [ ] Preview-only commands remain in a clearly separate path from the
      Python-matching hierarchy.

## Dialogs

Built and wired, but parity is unverified for each:

- [ ] Add URL, File Info, Duplicate, Properties, Progress, Batch, Drop target.
- [ ] Options (eight Python tabs plus the native Advanced page) - parity
      deferred.
- [ ] Scheduler and Queues manager (date/time controls, drag order, live
      refresh, close-while-running) - parity deferred.
- [ ] Columns, Toolbar, Font, Category editor, Grabber.
- [ ] Help topics, About and registration text.
- [ ] File Info and duplicate-prompt wording/flow - parity deferred.
- [ ] Modal focus/ownership, default buttons and Esc/close behaviour.

## Capture-facing UI

The popup, File Info workaround and extension UI contract are owned by
[`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md). Open there:

- [ ] Live Edge run of the staged packaged extension.
- [ ] Popup status wording and recent-capture/skip rendering against a real
      installed host.

## Explicitly not claimed

Passing automated UI tests cover behaviour and selected control properties,
not rendered parity. Nothing in this file clears the `ui_parity` gate, and no
item above should be marked done without the owner's own check.
