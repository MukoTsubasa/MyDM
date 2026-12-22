"""Focused UI tests for the packaged Chromium/Edge extension popup.

The popup script runs inside Node's ``vm`` module against a tiny fake DOM and
a fake ``chrome`` API.  Nothing is installed, no browser profile is touched and
no native binary is rebuilt.  Static assertions cover the size-kind fields the
content script and bulk picker send to the worker.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extension"

HARNESS = r"""
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const popupJsPath = process.argv[2];
const popupHtmlPath = process.argv[3];
const popupSrc = fs.readFileSync(popupJsPath, "utf8");
const html = fs.readFileSync(popupHtmlPath, "utf8");

// The popup must not embed an HTTP app link or an "open app" control.
assert.ok(!/openapp/i.test(popupSrc), "popup.js must not reference openapp");
assert.ok(!/http:\/\//i.test(popupSrc), "popup.js must not contain an HTTP URL");
assert.ok(!/https?:\/\/(?!x)/i.test(popupSrc.replace(/https\?:\/\/\\S\*/g, "")), "popup.js must not build http links");
assert.ok(!/openapp/i.test(html), "popup.html must not contain openapp");
assert.ok(!/Open app status page/i.test(html), "popup.html must not offer an Open app link");
assert.ok(/role="status"/.test(html), "status region should expose role=status");
assert.ok(/native messaging host/i.test(html), "initial status should name the native messaging host");
assert.ok(!/Desktop app is (running|offline)/i.test(html), "popup must not claim desktop app state");
assert.ok(/id="recentSkips"/.test(html), "popup.html needs the recent skips list");
assert.ok(/id="hostinfo"/.test(html), "popup.html needs the host info slot");

class El {
  constructor(tag, id) {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id || "";
    this.childNodes = [];
    this._text = "";
    this.className = "";
    this.checked = false;
    this.title = "";
    this.hidden = false;
    this.attrs = {};
    this.listeners = {};
  }
  get textContent() {
    return this.childNodes.length
      ? this.childNodes.map((c) => c.textContent).join("")
      : this._text;
  }
  set textContent(value) {
    this._text = String(value == null ? "" : value);
    this.childNodes = [];
  }
  appendChild(child) { this.childNodes.push(child); return child; }
  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return this.attrs[name]; }
  async fire(type) {
    for (const fn of (this.listeners[type] || [])) {
      await fn({ type, preventDefault() {}, stopPropagation() {} });
    }
  }
}

const byId = {};
for (const match of html.matchAll(/id="([^"]+)"/g)) {
  byId[match[1]] = new El("div", match[1]);
}
for (const id of ["capture", "detect", "hls", "bulk", "addpage", "captureDownload"]) {
  if (byId[id]) byId[id].tagName = "BUTTON";
}

let readyHandler = null;
const document = {
  getElementById(id) { return byId[id] || null; },
  createElement(tag) { return new El(tag); },
  createTextNode(text) { const node = new El("#text"); node._text = String(text); return node; },
  addEventListener(type, fn) { if (type === "DOMContentLoaded") readyHandler = fn; }
};

const STAMP = 1767268800000;
const stored = {
  captureDownloads: false,
  detectMedia: true,
  hlsBridge: true,
  incognitoAllowed: false,
  recentCaptures: [
    {
      url: "https://media.example/private/clip.mp4?token=SUPERSECRET#frag",
      filename: "clip.mp4", ok: true, size: 1048576, sizeKind: "AVERAGE", time: STAMP
    },
    {
      url: "https://cdn.example/path/photo.jpg?token=SECRET2",
      filename: "C:\\Users\\Someone\\photo.jpg", ok: false, size: 2048, sizeKind: "EXACT", time: STAMP
    },
    {
      url: "https://cdn.example/no-name.bin?token=SECRET3",
      ok: true, size: 0, sizeKind: "UNKNOWN", time: STAMP
    }
  ],
  recentSkips: [
    { reason: "manifest", time: STAMP },
    { reason: "https://leak.example/master.m3u8?token=LEAKME", time: STAMP },
    { reason: "range", time: 0 }
  ]
};

const sent = [];
const createdTabs = [];
const createdPages = [];
const downloadReplies = [];
const captureMode = process.env.MYDM_CAPTURE_MODE || "multi";
const captureItems = captureMode === "single"
  ? [{ url: "https://cdn.example/movie/720p/index.m3u8", quality: "720p", label: "720p", filename: "index.m3u8" }]
  : captureMode === "empty" ? []
  : [{ url: "https://cdn.example/movie/480p/index.m3u8", quality: "480p", label: "480p", filename: "index.m3u8" },
     { url: "https://cdn.example/movie/720p/index.m3u8", quality: "720p", label: "720p", filename: "index.m3u8" }];
let downloadThrow = false;
let closed = false;
const chrome = {
  runtime: {
    getURL(path) { return "chrome-extension://iomlkcbnpnamjpadiibpdkkkbfokcell/" + path; },
    async sendMessage(message) {
      sent.push(message);
      if (message && message.type === "status") {
        return {
          ok: true, connected: true, transport: "native", appVersion: "1.0.0",
          incognitoAllowed: false,
          counts: { queued: 2, active: 1, completed: 5 }
        };
      }
      if (message && message.type === "download") {
        if (downloadThrow) throw new Error("transport failed token=THROWSECRET");
        return downloadReplies.length ? downloadReplies.shift() : { ok: false, error: "native disconnected" };
      }
      if (message && message.type === "captureList") {
        return { ok: true, items: captureItems };
      }
      return { ok: false };
    }
  },
  storage: {
    local: {
      async get(defaults) {
        const out = Object.assign({}, defaults || {});
        for (const key of Object.keys(out)) {
          if (Object.prototype.hasOwnProperty.call(stored, key)) out[key] = stored[key];
        }
        return out;
      },
      async set(data) { Object.assign(stored, data || {}); }
    }
  },
  tabs: {
    async query() { return [{ id: 7, url: "https://example.com/page?x=1", title: "Example" }]; },
    async create(options) { createdTabs.push(options); return { id: 9 }; }
  }
};

const context = vm.createContext({
  document, chrome, window: { close() { closed = true; } },
  URL, console, setTimeout, clearTimeout
});

async function main() {
  vm.runInContext(popupSrc, context, { filename: popupJsPath });
  assert.equal(typeof readyHandler, "function", "popup must register DOMContentLoaded");
  await readyHandler();

  // Connection status is about the native messaging host, never the desktop app.
  const statusText = byId.status.textContent;
  assert.ok(statusText.includes("Native messaging host connected"), statusText);
  assert.ok(!/desktop/i.test(statusText), statusText);
  assert.ok(/on/.test(byId.status.className), byId.status.className);
  assert.ok(byId.meta.textContent.includes("via native"), byId.meta.textContent);
  assert.ok(byId.meta.textContent.includes("v1.0.0"), byId.meta.textContent);
  assert.ok(byId.meta.textContent.includes("incognito off"), byId.meta.textContent);
  assert.ok(byId.counts.textContent.includes("Host queue"), byId.counts.textContent);
  assert.ok(byId.counts.textContent.includes("queued 2"), byId.counts.textContent);
  assert.ok(byId.counts.textContent.includes("active 1"), byId.counts.textContent);
  assert.ok(byId.counts.textContent.includes("completed 5"), byId.counts.textContent);
  assert.ok(byId.hostinfo.textContent.includes("com.mydm.host"), byId.hostinfo.textContent);
  assert.equal(byId.capture.checked, false);
  assert.equal(byId.detect.checked, true);
  assert.equal(byId.hls.checked, true);

  // Recent captures: newest first, filename/hostname only, size kinds preserved.
  const recentRows = byId.recent.childNodes.map((n) => n.textContent);
  assert.equal(recentRows.length, 3, JSON.stringify(recentRows));
  assert.ok(recentRows[0].includes("cdn.example"), recentRows[0]);
  assert.ok(!recentRows[0].includes("no-name"), "hostname fallback must not include the path");
  assert.ok(recentRows[1].includes("photo.jpg"), recentRows[1]);
  assert.ok(recentRows[1].includes("2.00 KB (exact)"), recentRows[1]);
  assert.ok(recentRows[1].includes("failed"), recentRows[1]);
  assert.ok(recentRows[2].includes("clip.mp4"), recentRows[2]);
  assert.ok(recentRows[2].includes("~1.00 MB (average)"), recentRows[2]);
  assert.ok(!recentRows[1].includes("Users"), recentRows[1]);
  const skipRows = byId.recentSkips.childNodes.map((n) => n.textContent);
  assert.equal(skipRows.length, 3, JSON.stringify(skipRows));
  assert.ok(skipRows[0].startsWith("Partial (range) request skipped"), skipRows[0]);
  assert.ok(skipRows[1].startsWith("Skipped (reason not shown)"), skipRows[1]);
  assert.ok(!/leak|LEAKME|token/i.test(skipRows[1]), skipRows[1]);
  assert.ok(skipRows[2].startsWith("Streaming manifest skipped"), skipRows[2]);

  // No URL, query token, path, or unwhitelisted skip reason may reach the DOM.
  const domText = Object.values(byId)
    .map((node) => node.textContent + " " + node.title).join(" ");
  for (const secret of ["SUPERSECRET", "SECRET2", "SECRET3", "LEAKME", "token",
                        "leak.example", "Users", "private/clip", "no-name"]) {
    assert.ok(!domText.includes(secret), "leaked " + secret + " in popup DOM");
  }

  // "Add current page" goes to the worker as an explicit manual request.
  downloadReplies.push({ ok: true });
  await byId.addpage.fire("click");
  const downloadMsg = sent.find((m) => m && m.type === "download");
  assert.ok(downloadMsg, "addpage should send a download message");
  assert.equal(downloadMsg.url, "https://example.com/page?x=1");
  assert.equal(downloadMsg.title, "Example");
  assert.equal(downloadMsg.pageUrl, "https://example.com/page?x=1");
  assert.ok(byId.status.textContent.includes("Added to MyDM queue"), byId.status.textContent);

  // Host answered with a rejection: reported as rejected, not as disconnected,
  // and the raw error (which may contain a URL/token) is never echoed.
  downloadReplies.push({ ok: false, error: "unsupported URL https://leak.example/?token=REJECTSECRET" });
  await byId.addpage.fire("click");
  assert.ok(byId.status.textContent.includes("MyDM host rejected the request"), byId.status.textContent);
  assert.ok(!/not connected|unavailable/i.test(byId.status.textContent), byId.status.textContent);

  // Host unavailable/disconnected: distinct wording, raw error not echoed.
  downloadReplies.push({ ok: false, error: "native disconnected token=ERRSECRET" });
  await byId.addpage.fire("click");
  assert.ok(byId.status.textContent.includes("Native messaging host not connected or unavailable"), byId.status.textContent);
  assert.ok(!/rejected/i.test(byId.status.textContent), byId.status.textContent);

  // Undefined reply and a thrown send are both "unavailable".
  downloadReplies.push(null);
  await byId.addpage.fire("click");
  assert.ok(byId.status.textContent.includes("Native messaging host not connected or unavailable"), byId.status.textContent);
  downloadThrow = true;
  await byId.addpage.fire("click");
  downloadThrow = false;
  assert.ok(byId.status.textContent.includes("Native messaging host not connected or unavailable"), byId.status.textContent);
  for (const secret of ["REJECTSECRET", "ERRSECRET", "THROWSECRET", "leak.example", "unsupported URL", "disconnected"]) {
    assert.ok(!byId.status.textContent.includes(secret), "leaked " + secret + " in status: " + byId.status.textContent);
  }

  // The bulk picker is the only page the popup opens, and no HTTP app tab is opened.
  await byId.bulk.fire("click");
  assert.equal(closed, true, "opening the bulk picker should close the popup");
  assert.equal(createdPages.length, 0, "popup must not open HTTP pages");
  assert.equal(createdTabs.length, 1);
  assert.ok(createdTabs[0].url.includes("bulk.html?tabId=7"), createdTabs[0].url);
  assert.ok(createdTabs[0].url.startsWith("chrome-extension://iomlkcbnpnamjpadiibpdkkkbfokcell/"));
  assert.ok(!sent.some((m) => m && /appUrl|\/sync|\/ping/.test(JSON.stringify(m))));

  // Captured-stream list: Download reveals the collapsed list when more than
  // one file is captured; a single entry keeps its old behavior.
  assert.equal(byId.captureDownload.tagName, "BUTTON", "Download is a keyboard-focusable button");
  if (captureMode === "empty") {
    assert.equal(byId.captureDownload.disabled, true, "Download is disabled with no captured streams");
    assert.equal(byId.captureList.childNodes.length, 0);
    const before = sent.length;
    await byId.captureDownload.fire("click");
    assert.equal(sent.length, before, "a disabled Download sends nothing");
  } else {
    assert.equal(byId.captureDownload.disabled, false);
    assert.equal(byId.captureList.hidden, true, "capture list starts collapsed");
    assert.equal(byId.captureList.childNodes.length, captureMode === "single" ? 1 : 2);
    assert.equal(byId.captureDownload.getAttribute("aria-expanded"), "false");
    const before = sent.length;
    await byId.captureDownload.fire("click");
    const after = sent.slice(before);
    if (captureMode === "single") {
      assert.equal(byId.captureList.hidden, true, "single entry keeps the list as-is");
      assert.equal(byId.captureDownload.getAttribute("aria-expanded"), "false");
      assert.equal(after.filter((m) => m.type === "download").length, 1);
      assert.equal(after.filter((m) => m.type === "bulkDownload").length, 0);
    } else {
      assert.equal(byId.captureList.hidden, false, "Download must reveal the list");
      assert.equal(byId.captureDownload.getAttribute("aria-expanded"), "true");
      const batches = after.filter((m) => m.type === "bulkDownload");
      assert.equal(batches.length, 1, "one batch, never duplicate per-item downloads");
      assert.equal(batches[0].items.length, 2);
      assert.ok(!after.some((m) => m.type === "download"));
      await byId.captureDownload.fire("click");
      assert.equal(byId.captureList.hidden, false, "a second press keeps the list open");
      assert.equal(sent.filter((m) => m.type === "bulkDownload").length, 1,
        "a second press must not resend the same capture batch");
    }
  }

  console.log("popup ok");
}

main().catch((error) => {
  console.error(error && error.stack || error);
  process.exitCode = 1;
});
"""


class ExtensionPopupUiTest(unittest.TestCase):
    def setUp(self):
        self.node = shutil.which("node")
        if not self.node:
            self.skipTest("node is required for the popup UI harness")

    def _run_popup(self, capture_mode="multi"):
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "popup_ui_harness.js"
            harness.write_text(HARNESS, encoding="utf-8")
            env = dict(os.environ, MYDM_CAPTURE_MODE=capture_mode)
            try:
                proc = subprocess.run(
                    [self.node, str(harness), str(EXTENSION / "popup.js"),
                     str(EXTENSION / "popup.html")],
                    capture_output=True, encoding="utf-8", errors="replace",
                    timeout=60, env=env)
            except subprocess.TimeoutExpired as exc:
                stdout = exc.stdout or ""
                stderr = exc.stderr or ""
                if isinstance(stdout, bytes):
                    stdout = stdout.decode("utf-8", "replace")
                if isinstance(stderr, bytes):
                    stderr = stderr.decode("utf-8", "replace")
                self.fail("popup harness timed out\n" + stdout + "\n" + stderr)
            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
            self.assertEqual(proc.returncode, 0, stdout + "\n" + stderr)
            self.assertIn("popup ok", stdout)

    def test_popup_ui_contract(self):
        self._run_popup()

    def test_popup_capture_download_reveals_list(self):
        # Multiple captured files: Download must show the list as well.
        self._run_popup("multi")

    def test_popup_capture_single_entry_stays_collapsed(self):
        # One captured file keeps the old download-only behavior.
        self._run_popup("single")

    def test_popup_capture_download_disabled_when_empty(self):
        self._run_popup("empty")

    def test_popup_sources_drop_http_app_link(self):
        popup_js = (EXTENSION / "popup.js").read_text(encoding="utf-8")
        popup_html = (EXTENSION / "popup.html").read_text(encoding="utf-8")
        for text, name in ((popup_js, "popup.js"), (popup_html, "popup.html")):
            self.assertNotIn("openapp", text, name)
            self.assertNotIn("127.0.0.1", text, name)
        self.assertNotIn("Open app status page", popup_html)
        self.assertIn("com.mydm.host", popup_js)
        self.assertIn("Native messaging host", popup_js)
        self.assertIn("role=\"status\"", popup_html)
        self.assertIn("id=\"recentSkips\"", popup_html)
        self.assertIn("id=\"captureList\"", popup_html)
        self.assertIn("id=\"captureDownload\"", popup_html)
        self.assertIn("aria-expanded", popup_html)

    def test_content_size_contract(self):
        content = (EXTENSION / "content.js").read_text(encoding="utf-8")
        self.assertNotIn("const sizes = new Map()", content)
        self.assertNotIn("sizes.set(url, items[0].size)", content)
        self.assertNotIn("sizes.get(", content)
        self.assertIn("const sizeInfo = new Map()", content)
        for token in ("'EXACT'", "'AVERAGE'", "'PEAK'", "'UNKNOWN'",
                      "fileSize: entry.size, sizeKind: entry.kind",
                      "fileSize: entry.size, sizeKind: entry.kind }",
                      "sizeFields(candidate.url)", "bulkSizeFields(c.url)",
                      "type: 'probeSizes'", "type: 'streamSizes'",
                      "type: 'showFileInfo'", "type: 'downloadAll'",
                      "!isManifestCandidate(candidate) && !isSegmentUrl(candidate.url)"):
            self.assertIn(token, content)
        # showFileInfo must carry size fields from the candidate, not a bare object.
        self.assertEqual(content.count("}, sizeFields(candidate.url)), (resp) => {"), 2)
        # The requested manifest is never assigned a rendition size.
        self.assertIn("if (resolvedUrl === manifestUrl) return;", content)
        # Every ok reply uses neutral accepted wording; no claim that the File
        # Info dialog is visible / the desktop app opened.
        self.assertNotIn("Opened Download File Info", content)
        self.assertNotIn("download_persisted", content)
        self.assertNotIn("Address sent to MyDM'", content)
        self.assertEqual(content.count("'Request accepted by MyDM host'"), 2)
        self.assertIn("'MyDM host did not accept the request'", content)
        self.assertIn("MyDM host accepted ${", content)
        self.assertNotIn("sizes.set(", content)
        # Active-file tracking keeps only the playing file's streams.
        for token in ("refreshActiveMedia", "belongsToActiveMedia", "mediaFileKey",
                      "mediaSourceOf", "source[src]", "watchNavigation",
                      "type: 'activeMedia'"):
            self.assertIn(token, content)
        # Download always reveals the capture list when more than one file is
        # captured; it never toggles the list closed again.
        start = content.index("function primaryDownload(")
        end = content.index("\n  }", start)
        body = content[start:end]
        self.assertIn("showDropdown(element, btn)", body)
        self.assertNotIn("toggleDropdown(element, btn)", body)

    def test_content_manifest_detected_by_mime_not_only_suffix(self):
        content = (EXTENSION / "content.js").read_text(encoding="utf-8")
        # Manifest classification covers playlist MIME, including extensionless URLs.
        self.assertIn("function isManifestMime(mime)", content)
        self.assertIn("/mpegurl|dash\\+xml/i.test(String(mime || ''))", content)
        self.assertIn("function isManifestCandidate(candidate)", content)
        self.assertIn("return isManifestUrl(candidate.url) || isManifestMime(candidate.mime);", content)
        # Extensionless playlist MIME candidates can be admitted and are
        # classified as manifests by requestStreamMeta.
        self.assertIn("|| isManifestMime(mime)))) return;", content)
        self.assertIn(".filter((candidate) => isManifestCandidate(candidate))", content)
        # Direct-media probing excludes manifest candidates by suffix OR MIME
        # while still probing ordinary direct media.
        self.assertIn(".filter((candidate) => !sizeInfo.has(candidate.url) &&", content)
        self.assertIn("!isManifestCandidate(candidate) && !isSegmentUrl(candidate.url))", content)
        self.assertIn("sendMessage({ type: 'probeSizes', urls }", content)
        self.assertNotIn("Array.from(candidates.keys()).filter((u) =>\n      !sizeInfo.has(u) && !isManifestUrl(u)", content)
        # Size labels and fields refuse manifest candidates by suffix OR MIME.
        self.assertIn("if (isManifestCandidate(candidates.get(url))) return null;", content)
        self.assertIn("if (!url || isSegmentUrl(url)) return null;\n    // Manifest candidates", content)
        # bestCandidate does not treat an extensionless playlist as direct media.
        self.assertIn("const direct = owned.find((c) => !isManifestCandidate(c) && !c.segment);", content)
        self.assertIn("const standalone = list.filter((c) => !isManifestCandidate(c) && !c.segment);", content)

    def test_content_button_shadow_isolation_and_dedupe(self):
        content = (EXTENSION / "content.js").read_text(encoding="utf-8")
        # Floating button/tooltip/dropdown/toast live in a shadow root so page
        # CSS cannot split the bar's children apart; geometry is measured, not
        # a hard-coded 172px guess, and resizes/zoom re-anchor.
        self.assertIn("uiHost.attachShadow({ mode: 'open' })", content)
        self.assertIn("function uiRootNode()", content)
        self.assertIn("function uiQuery(selector)", content)
        self.assertIn("const width = Math.max(1, Math.round(btn.getBoundingClientRect().width || 0));", content)
        self.assertNotIn("rect.right - 172", content)
        self.assertIn("ResizeObserver(() => repositionAll())", content)
        self.assertIn("window.addEventListener('resize', unpinAll);", content)
        self.assertIn("event.composedPath()", content)
        # Observed response metadata is applied, not thrown away: size from
        # the worker's mediaDetected message and the Content-Disposition name.
        self.assertIn("if (message.size) setSize(key, message.size, message.sizeKind || 'EXACT');", content)
        self.assertIn("if (defined && message.filename && !defined.filename) defined.filename = message.filename;", content)
        self.assertIn("function candidateName(candidate)", content)
        # File Info is single-flight per candidate; document-type error bodies
        # are rejected at candidate admission.
        self.assertIn("if (pendingInfo.has(candidate.url)) return;", content)
        self.assertIn("isDocumentMime(mime)", content)
        # The overlay is cleared on SPA navigation instead of leaving a stale bar.
        self.assertIn("clearButtons();", content)
        self.assertIn("pendingInfo.clear();", content)

    def test_extension_docs_and_links(self):
        doc = (ROOT / "native" / "BROWSER_EXTENSION.md").read_text(encoding="utf-8")
        self.assertIn("com.mydm.host", doc)
        self.assertIn("iomlkcbnpnamjpadiibpdkkkbfokcell", doc)
        # Extension-only staging; no native rebuild/installer or Program Files edits.
        self.assertIn("Extension-only staging against the already-installed `com.mydm.host`", doc)
        self.assertIn("no native app rebuild, no\n  installer rebuild/run, no reinstall and no modification of the installed\n  copy under Program Files", doc)
        self.assertIn("Load unpacked", doc)
        self.assertIn("edge://extensions", doc)
        self.assertIn("Developer mode", doc)
        self.assertIn("native/installer", doc)
        self.assertIn("installed extension in the install tree is never touched", doc)
        self.assertNotIn("rebuild/reinstall through", doc)
        # Staging must start from a copy of the installed packaged extension
        # (keyed manifest + production worker), never the repo folder directly.
        self.assertNotIn("repository working copy", doc)
        self.assertIn("Make a writable copy of the **installed packaged extension** directory", doc)
        self.assertIn("Never overlay the repo `manifest.json`", doc)
        self.assertIn("unkeyed/unauthorized local extension ID", doc)
        self.assertIn("com.mydm.preview.host", doc)
        self.assertIn("const NATIVE_PREVIEW = chrome.runtime.getManifest().short_name === 'MyDM Native';", doc)
        self.assertIn("const NATIVE_PREVIEW = true; /* native-only production package */", doc)
        self.assertIn("const HOST_NAME = NATIVE_PREVIEW ? 'com.mydm.preview.host' : 'com.mydm.host';", doc)
        self.assertIn("const HOST_NAME = 'com.mydm.host';", doc)
        self.assertIn("no native build, no installer, no Program Files edits", doc)
        # Repo (untransformed) worker: false branch keeps the production
        # host name but permits the legacy HTTP fallback; the preview host
        # is only selected when NATIVE_PREVIEW is true.
        self.assertIn("The false branch selects the production host name", doc)
        self.assertNotIn("`MyDM`), which selects `com.mydm.preview.host`", doc)
        # Staging uses a fresh GUID-named folder; never recursively delete
        # a fixed preexisting target.
        self.assertIn("[guid]::NewGuid()", doc)
        self.assertIn("uniquely named staging root", doc)
        self.assertNotIn("Remove-Item -LiteralPath $stage -Recurse -Force", doc)
        self.assertIn("only after verifying", doc)
        # Browser captures are public-literal only (no DNS in the worker;
        # native still enforces resolution/redirect safety).
        self.assertIn("public-literal", doc)
        self.assertIn("not resolved in the worker", doc)
        # Same-ID collision mitigation: disposable Edge profile, per-user host.
        self.assertIn("separate/disposable Edge profile", doc)
        self.assertIn("--user-data-dir", doc)
        self.assertIn("per-user registered", doc)
        self.assertIn("Live verification status", doc)
        self.assertIn("not yet been run in a live Edge profile", doc)
        self.assertIn("pending (Savant/owner)", doc)
        # Neutral File Info wording and no GUI-visible claim.
        self.assertIn("Request accepted by MyDM host", doc)
        self.assertIn("never says the File Info dialog was opened", doc)
        # Storage privacy: the worker ring retains only the URL origin.
        self.assertIn("Storage privacy", doc)
        self.assertIn("only the scheme+host origin of", doc)
        self.assertIn("paths, queries and fragments", doc)
        self.assertNotIn("still stores `url`, which may be a full signed URL", doc)
        # Manifest MIME guard is documented.
        self.assertIn("playlist MIME", doc)
        self.assertIn("extensionless", doc)
        # Links are current in both READMEs.
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("[`native/BROWSER_EXTENSION.md`](native/BROWSER_EXTENSION.md)", readme)
        self.assertIn("extension-only staging", readme)
        native_readme = (ROOT / "native" / "README.md").read_text(encoding="utf-8")
        self.assertIn("[`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md)", native_readme)
        self.assertIn("extension-only staging", native_readme)

    def test_bulk_size_contract(self):
        bulk = (EXTENSION / "bulk.js").read_text(encoding="utf-8")
        self.assertNotIn("transferSize ||", bulk)
        self.assertIn("sizeKind: knownHint ? 'UNKNOWN' : ''", bulk)
        self.assertIn("item.size = i.size;", bulk)
        self.assertIn("item.fileSize = i.size;", bulk)
        self.assertIn("item.sizeKind = 'UNKNOWN';", bulk)
        # Bulk picker classification is config-driven (classify.js snapshot
        # passed as executeScript args), not a private manifest regex copy.
        self.assertIn("args: [classifierConfig()]", bulk)
        self.assertIn("manifest: MANIFEST.test(href)", bulk)
        self.assertIn("stream manifest", bulk)
        self.assertIn("does not download them as complete streams", bulk)
        self.assertIn("native messaging host", bulk)
        self.assertIn("MyDM host accepted", bulk)


if __name__ == "__main__":
    unittest.main()
