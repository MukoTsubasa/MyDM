# Roadmap - scheduler, queues, view and capture

Open and unverified items only. Done engine work and stage logs are not kept
here; see [`../native/PARITY_STATUS.md`](../native/PARITY_STATUS.md) for current
status and [`../native/UI_PARITY.md`](../native/UI_PARITY.md) for the deferred UI
checklist. UI parity is deferred at the owner's request; the owner will test the
UI personally.

Visual mockup: [`mydm_original_ui_preview.html`](mydm_original_ui_preview.html)
is a layout/typography/sidebar/toolbar reference only. It is not a behaviour
specification, and its JavaScript is not download or queue logic.

Where the queue-refinement plan and the IDM scheduler plan conflict, the queue
refinement wins (for example: new queues start stopped, completed jobs leave
their queue, errors sink to the bottom).

## Scheduler and queues

- [ ] Owner sign-off of the Scheduler and Queues-manager dialogs against the
      live Python UI: date/start-time/stop-time controls, weekday controls for
      recurring rules, drag-to-reorder with insertion marker, live refresh that
      preserves selection and pending edits, dirty Apply/Discard/Cancel, and
      close-while-running semantics.
- [ ] Sidebar and toolbar queue state, counts, labels and context menus checked
      against the live model, including Main/Default naming.
- [ ] Queue start/stop and "Start Download" entry points confirmed not to
      bypass per-queue or global file limits, and not to start a stopped queue
      merely because it has members.
- [ ] Manual 100/125/150% DPI and real local-server checks for queue ordering,
      pause/stop/resume, error handling and multi-queue concurrency.
- [ ] Synchronization queue UI remains limited to the existing scheduler
      fields; a fuller periodic-sync surface is unbuilt and unverified.

## Download list and View menu

- [ ] Pinned-column layout: File Name pinned left with a right-edge grip,
      Description pinned right with a left-edge grip, middle columns scrolling
      independently. The native build uses one ListView and migrates the old
      pinned widths into ordinary column widths; the pin behaviour itself is
      not implemented.
- [ ] Directional grip math, minimum-width clamping, narrow-window display
      clamping that does not overwrite user-preferred widths, and DPI-rounding
      checks.
- [ ] View-menu parity: show/hide categories, arrange-by keys and direction,
      toolbar customization and sizes, URL-list columns dialog, font and
      language entries.
- [ ] Column order/visibility/width persistence for hidden columns, manual
      widths, header drag and restart, including migration from older settings.

## Browser capture (XDM comparison)

- [ ] Live Edge/Chromium takeover run of the staged packaged extension against
      the installed host.
- [ ] Persisted capture sizes: the extension sends size hints, but the native
      rows/queue do not yet persist them; a shown hint is not the queued size.
- [ ] Desktop auto-launch/focus: there is no launch command, and a connected
      popup does not mean the desktop window is running.
- [ ] HLS playlist bridge remains experimental and off by default; verify the
      size/signature/response bounds and keep the UI from claiming general
      streaming support.
- [ ] Media candidate quality: false-positive MIME, standalone segment
      exclusion, dedupe by tab/source, bounded caches, and one-use signed
      manifest URLs against real sites.
- [ ] Bulk picker edge cases: very large pages, CORS/inaccessible resources,
      repeated URLs, cancellation, and no unintended page reload.
- [ ] Privacy: confirm no signed URLs, cookies, authorization values or raw
      bodies appear in status responses or logs.
- [ ] Legacy HTTP-fallback IPC (in the old Python build only) still needs its
      Host/Origin/rebinding/body-limit/authentication review if that fallback is
      ever shipped again.
- [ ] Cross-browser checks: Chromium MV3 lifecycle, Edge, Firefox packaging if
      offered, incognito/cookie-store separation, redirect and file-name
      prompts.

## Deferred by scope

- Periodic synchronization with replace-on-change, automatic retry policy,
  DRM bypass, universal site extraction, automatic split-track merging and
  subtitle handling are out of scope unless implemented and tested separately.
- The `download_dns_pinning` and `ui_parity` gates remain separate blockers;
  this roadmap does not clear either.
