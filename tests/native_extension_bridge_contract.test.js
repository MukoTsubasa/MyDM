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

test('manifest captures route to media on both sides of the bridge', () => {
  const bg = read('extension/background.js');
  assert.match(bg, /function enqueueActionFor\(dto\)/);
  assert.match(bg, /postToApp\(enqueueActionFor\(dto\), dto\)/);
  assert.match(bg, /nativeRequest\(captureAction/);
  const cpp = read('native/main.cpp');
  const start = cpp.indexOf('bool capture_looks_like_manifest(');
  const end = cpp.indexOf('int native_host()', start);
  assert.ok(start >= 0 && end > start);
  const dispatcher = cpp.slice(start, end);
  assert.match(dispatcher, /if \(!capture_looks_like_manifest\(source\)\)\s*\n\s*return fail\("media action requires a manifest URL"\)/);
  assert.match(dispatcher, /enqueue_manifest_capture\(store, profile, source/);
  assert.match(dispatcher, /capture_looks_like_manifest\(item\)/);
});

test('manifest bodies are sniffed by prefix on both sides', () => {
  const cpp = read('native/capture_parity.h');
  assert.match(cpp, /enum class ManifestBodyKind \{ none, hls, dash \}/);
  assert.match(cpp, /body\.compare\(start, 4, "<MPD"\) == 0/);
  const hook = read('extension/hls-hook.js');
  assert.match(hook, /rest\.startsWith\('<MPD'\)/);
  assert.match(hook, /isManifestType/);
  const bg = read('extension/background.js');
  assert.match(bg, /function manifestKind\(body\)/);
  assert.match(bg, /mimeType: manifestKind\(stored\.body\) === 'dash'/);
});

test('failed responses are never offered and navigation clears captures', () => {
  const bg = read('extension/background.js');
  assert.match(bg, /details\.statusCode < 200 \|\| details\.statusCode >= 300/);
  assert.match(bg, /changeInfo\.status === 'loading' \|\| typeof changeInfo\.url === 'string'/);
  assert.match(bg, /resetCaptureList\(tabId\)/);
  assert.match(bg, /frameId === 0\) resetCaptureList\(details\.tabId\)/);
  assert.match(bg, /chrome\.tabs\.onRemoved\.addListener\(\(tabId\) => resetCaptureList\(tabId\)\)/);
  const watcher = read('extension/request-watcher.js');
  assert.match(watcher, /if \(rec\.status < 200 \|\| rec\.status >= 300\) return null;/);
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
