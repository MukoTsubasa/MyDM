/* Static bridge-contract checks for the Phase 2 extension <-> native DTO.
 *
 * companion to tests/native_extension_bridge.js, which needs a full isolated
 * Windows build (native/out/MyDM.exe) and cannot run in a source-only checkout.
 * No network, no host process.
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

test('DTO strips Range and carries the signed URL only as a hint', () => {
  const bg = read('extension/background.js');
  assert.match(bg, /lower === 'range' \|\| lower === 'if-range'/);
  assert.ok(!/requestHeaders: o\.requestHeaders/.test(bg),
    'buildCapture must not forward raw request headers');
  assert.match(bg, /if \(o\.finalUrl\) dto\.finalUrl = o\.finalUrl/);
});

test('bulkEnqueue consumes watcher evidence when present', () => {
  const bg = read('extension/background.js');
  const start = bg.indexOf('async function bulkEnqueue(');
  const end = bg.indexOf('\nasync function ', start + 10);
  assert.ok(start >= 0 && end > start);
  const body = bg.slice(start, end);
  assert.match(body, /RequestWatcher\.find\(u\.href\)/);
  assert.match(body, /url: u\.href,\s*\n\s*finalUrl: observed\.url/);
  assert.match(body, /observed: true/);
  assert.match(body, /manual: false/);
  assert.match(body, /cookies: observed\.cookies/);
  assert.match(body, /requestHeaders: hdrs/);
});

test('mediaDetected includes the watcher originUrl', () => {
  const bg = read('extension/background.js');
  const start = bg.indexOf("type: 'mediaDetected'");
  assert.ok(start >= 0);
  const block = bg.slice(start, start + 700);
  assert.match(block, /originUrl: \(watched && watched\.originUrl\) \|\| details\.url/);
});

test('native normalizer keeps the durable URL and reduces the Referer', () => {
  const cpp = read('native/capture_parity.h');
  assert.match(cpp, /c\.url = c\.original_url\.empty\(\)/);
  assert.match(cpp, /c\.final_url = http_url\(first\(source, "finalUrl", "url"\)\)/);
  assert.match(cpp, /filter_headers_for_cross_origin_hop\(/);
  assert.match(cpp, /key == "referer"\) \{ had_referer = true; continue; \}/);
  const main = read('native/main.cpp');
  assert.ok(!/row\.url = capture\.final_url/.test(main));
  assert.match(main, /row\.url = capture\.url;/);
});
