/* Focused tests of the actual Edge/Chromium MV3 worker event paths.
 *
 * Loads extension/request-watcher.js and extension/background.js into a Node
 * VM with a disposable Chromium + native-Port shim. By default the worker
 * source is transformed with the exact release.ps1 rewrite strings (the
 * staged packaged Edge worker: NATIVE_PREVIEW=true, HOST_NAME
 * 'com.mydm.host', manifest short_name 'MyDM'), so these tests exercise the
 * packaged native-only path the installed Edge extension runs. One legacy
 * test opts out of the transform to cover the repo build's HTTP fallback.
 * No browser, no installed host, no HTTP/fetch on the packaged path.
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const EXT = path.join(__dirname, '..', 'extension');
const BG_RAW = fs.readFileSync(path.join(EXT, 'background.js'), 'utf8');
// Exact release.ps1 substitution strings (test-only transform; the
// production packaging step itself is unchanged and not run here).
const BG_PACKAGED = BG_RAW
  .replace("const NATIVE_PREVIEW = chrome.runtime.getManifest().short_name === 'MyDM Native';",
           "const NATIVE_PREVIEW = true; /* native-only production package */")
  .replace("const HOST_NAME = NATIVE_PREVIEW ? 'com.mydm.preview.host' : 'com.mydm.host';",
           "const HOST_NAME = 'com.mydm.host';");
assert.ok(BG_PACKAGED.includes("const NATIVE_PREVIEW = true; /* native-only production package */"),
  'packaged transform must apply the native-only marker');
assert.ok(BG_PACKAGED.includes("const HOST_NAME = 'com.mydm.host';"),
  'packaged transform must pin the production host');
assert.ok(!BG_PACKAGED.includes('com.mydm.preview.host'),
  'packaged worker must not retain the preview host');
const RW = fs.readFileSync(path.join(EXT, 'request-watcher.js'), 'utf8');
const CLASSIFY = fs.readFileSync(path.join(EXT, 'classify.js'), 'utf8');
const CONTENT = fs.readFileSync(path.join(EXT, 'content.js'), 'utf8');

function event() {
  const listeners = [];
  return {
    addListener(fn) { listeners.push(fn); },
    removeListener(fn) {
      const i = listeners.indexOf(fn);
      if (i >= 0) listeners.splice(i, 1);
    },
    fire(...args) { for (const fn of listeners.slice()) fn(...args); },
    get length() { return listeners.length; }
  };
}

function makeEnv(opts = {}) {
  const state = {
    nativeRequests: [], cancels: [], erases: [], menusCreated: [], createErrors: [],
    existingMenuIds: new Set(opts.existingMenuIds || []),
    menuRemoveAll: 0, removeAllDone: false, fetchCalls: 0, sent: [], taskSeq: 0,
    tabMessages: [],
    enqueueMode: opts.enqueueMode || 'persisted',
    syncMode: opts.syncMode || 'ok',
    syncDelayMs: opts.syncDelayMs || 0,
    connectFailures: opts.connectFailures || 0,
    fileInfoMode: opts.fileInfoMode || 'duplicate'
  };
  const stored = Object.assign({}, opts.stored || {});
  const storageChanges = event();
  const web = {
    onSendHeaders: event(), onHeadersReceived: event(),
    onCompleted: event(), onErrorOccurred: event()
  };
  const runtime = {
    onMessage: event(), onStartup: event(), onInstalled: event(),
    // Packaged manifest identity (short_name 'MyDM'); the packaged
    // transform above, not the manifest, pins the native-only constants.
    getManifest: () => ({ version: '9.9.9', short_name: opts.shortName || 'MyDM' }),
    connectNative(name) {
      assert.equal(name, 'com.mydm.host');
      if (state.connectFailures > 0) {
        state.connectFailures--;
        throw new Error('synchronous native connect failure');
      }
      const onMessage = event();
      const onDisconnect = event();
      const emit = (msg) => onMessage.fire(msg);
      const ok = (msg, extra) => emit(Object.assign({ id: msg.id, ok: true }, extra));
      const reply = (msg) => setTimeout(() => {
        switch (msg.action) {
          case 'sync':
            if (state.syncMode === 'fail') {
              emit({ id: msg.id, ok: false, error: 'native sync failed' });
            } else {
              ok(msg, { enabled: true, allowed_extensions: [], blocked_sites: [],
                        blocked_urls: [], appVersion: '1.0.2', policyVersion: 1 });
            }
            break;
          case 'status': ok(msg, { queued: 2, active: 1, completed: 3 }); break;
          case 'ping': ok(msg, { name: 'MyDM Native Preview' }); break;
          case 'enqueue':
            if (state.enqueueMode === 'timeout') return; // no reply at all
            if (state.enqueueMode === 'fail') {
              emit({ id: msg.id, ok: false, error: 'native enqueue failed' });
            } else if (state.enqueueMode === 'generic') {
              ok(msg, {}); // generic ok proves no persisted job
            } else if (state.enqueueMode === 'displayOnly') {
              ok(msg, { accepted_for_display: true, download_persisted: false });
            } else {
              // Default host settings prompt: persisted awaiting placeholder.
              ok(msg, { taskId: 'T' + (++state.taskSeq), filename: msg.filename || 'file.bin',
                        accepted_for_display: true, download_persisted: true,
                        prompt_required: true });
            }
            break;
          case 'media':
            // Same persisted-job ack shape as enqueue: media is a real job.
            ok(msg, { taskId: 'M' + (++state.taskSeq),
                     filename: msg.filename || 'stream.m3u8' });
            break;
          case 'batch':
            // Deliberately unindexed/uneven: skip every second item so a
            // results[] built from it would shift labels.
            ok(msg, { items: (msg.items || []).filter((_, i) => i % 2 === 0)
                        .map((it, i) => ({ id: 'B' + i, filename: it.filename })) });
            break;
          case 'probe': {
            const sizes = {};
            for (const u of (msg.urls || [])) sizes[u] = 1234 + String(u).length;
            ok(msg, { sizes }); // no sizeKinds: never fabricate estimates
            break;
          }
          case 'fileInfo':
            // The echoed message id stays under `id`; job identity is taskId.
            ok(msg, { taskId: 'persist-1', accepted_for_display: false,
                      download_persisted: true, filename: msg.filename });
            break;
          default: ok(msg, {});
        }
      }, msg.action === 'sync' ? state.syncDelayMs : 0);
      const port = {
        onMessage, onDisconnect,
        disconnect() {},
        postMessage(msg) {
          state.nativeRequests.push(JSON.parse(JSON.stringify(msg)));
          reply(msg);
        }
      };
      return port;
    }
  };
  const chrome = {
    runtime,
    storage: {
      onChanged: storageChanges,
      local: {
        get: async (keys) => {
          if (Array.isArray(keys)) {
            const out = {};
            for (const k of keys) if (k in stored) out[k] = stored[k];
            return out;
          }
          const out = Object.assign({}, keys || {});
          for (const k of Object.keys(out)) if (k in stored) out[k] = stored[k];
          return out;
        },
        set: async (data) => {
          const changes = {};
          for (const k of Object.keys(data || {})) {
            changes[k] = { newValue: data[k] };
            stored[k] = data[k];
          }
          setTimeout(() => storageChanges.fire(changes, 'local'), 0);
        }
      }
    },
    downloads: {
      onCreated: event(), onDeterminingFilename: event(),
      ui: { setUiOptions: async () => {} },
      cancel: async (id) => { state.cancels.push(id); },
      erase: async (q) => { state.erases.push(q); },
      search: async (q) => [{ id: q.id, state: 'in_progress' }]
    },
    action: { setBadgeText: (o) => state.sent.push(o) },
    cookies: {
      getAll: async () => opts.largeCookieBytes
        ? [{ name: 'sid', value: 'c'.repeat(opts.largeCookieBytes) }] : []
    },
    extension: { isAllowedIncognitoAccess: async () => false },
    permissions: { request: (p, cb) => { if (cb) cb(false); return Promise.resolve(false); } },
    webNavigation: { getFrame: async () => null },
    tabs: {
      onUpdated: event(),
      sendMessage: async (id, msg) => { state.tabMessages.push({ id, msg }); },
      query: async () => [{ id: 7, url: 'https://site.test/page' }],
      create: async () => {},
      get: async (id) => ({ id, url: 'https://site.test/page', title: 'Page' })
    },
    contextMenus: {
      onClicked: event(),
      create: (m) => {
        state.menusCreated.push(m.id);
        if (state.existingMenuIds.has(m.id)) {
          state.createErrors.push(m.id);
          throw new Error('duplicate context menu id');
        }
        state.existingMenuIds.add(m.id);
      },
      // Callback-style with a controllable completion delay: removal only
      // takes effect (existing IDs cleared) when the callback fires.
      removeAll: (cb) => {
        state.menuRemoveAll++;
        setTimeout(() => {
          state.existingMenuIds.clear();
          state.removeAllDone = true;
          if (cb) cb();
        }, opts.removeAllDelayMs || 0);
      }
    },
    scripting: {
      getRegisteredContentScripts: async () => [],
      registerContentScripts: async () => {},
      unregisterContentScripts: async () => {}
    },
    commands: { onCommand: event() },
    notifications: { create: async () => {} },
    webRequest: web
  };

  let context;
  context = vm.createContext({
    console, URL, setTimeout, clearTimeout, AbortController,
    navigator: { userAgent: 'worker-test' },
    fetch() {
      state.fetchCalls++;
      if (opts.httpSyncOk) {
        return Promise.resolve({
          ok: true,
          json: async () => ({ enabled: true, allowed_extensions: [], blocked_sites: [],
                               blocked_urls: [], appVersion: '0.9.0', policyVersion: 1 })
        });
      }
      throw new Error('HTTP fallback prohibited');
    },
    chrome,
    importScripts(file) {
      if (file === 'request-watcher.js') {
        vm.runInContext(RW, context, { filename: 'request-watcher.js' });
      } else if (file === 'classify.js') {
        vm.runInContext(CLASSIFY, context, { filename: 'classify.js' });
      } else {
        assert.fail('unexpected importScripts: ' + file);
      }
    }
  });
  vm.runInContext(opts.packaged === false ? BG_RAW : BG_PACKAGED, context,
    { filename: 'background.js' });

  const tick = (ms = 25) => new Promise((r) => setTimeout(r, ms));
  const fireMessage = (msg, sender = {}) => new Promise((resolve) =>
    runtime.onMessage.fire(msg, sender, resolve));
  const observeGet = (o = {}) => {
    const url = o.url || 'https://site.test/file.bin';
    const requestId = o.requestId || 'r1';
    web.onSendHeaders.fire({ requestId, url, method: o.method || 'GET', type: o.type || 'main_frame',
      tabId: 7, frameId: 0, requestHeaders: o.requestHeaders || [] });
    web.onHeadersReceived.fire({ requestId, url, method: 'GET', type: 'main_frame',
      tabId: 7, frameId: 0, statusCode: o.status == null ? 200 : o.status,
      responseHeaders: o.headers || [{ name: 'Content-Length', value: '4321' }] });
  };
  const fireDownload = (extra = {}) => chrome.downloads.onDeterminingFilename.fire(
    Object.assign({
      id: 42, url: 'https://site.test/file.bin', finalUrl: 'https://site.test/file.bin',
      filename: 'file.bin', referrer: 'https://site.test/page',
      fileSize: -1, totalBytes: -1, mime: 'application/octet-stream'
    }, extra),
    () => {}
  );
  return { state, stored, context, chrome, runtime, web, tick,
           fireMessage, observeGet, fireDownload };
}

const enqueues = (env) => env.state.nativeRequests.filter((m) => m.action === 'enqueue');

test('observed 2xx GET is handed off only after a persisted native job ack', async () => {
  const env = makeEnv();
  await env.tick();
  env.observeGet({ headers: [{ name: 'Content-Length', value: '4321' }] });
  env.fireDownload();
  await env.tick(100);

  assert.deepEqual(env.state.cancels, [42]);
  const enq = enqueues(env)[0];
  assert.ok(enq);
  assert.equal(enq.observed, true);
  assert.equal(enq.fileSize, 4321);
  assert.equal(enq.sizeKind, 'EXACT');
  assert.equal(env.state.fetchCalls, 0);
  const recent = env.stored.recentCaptures;
  assert.equal(recent.length, 1);
  assert.equal(recent[0].size, 4321);
  assert.equal(recent[0].sizeKind, 'EXACT');
  // Signed query/path tokens must never be retained in the ring.
  assert.equal(recent[0].url, 'https://site.test/');
});

test('generic ok, pending prompt, failure and timeout never cancel the browser download', async () => {
  for (const mode of ['generic', 'displayOnly', 'fail', 'timeout']) {
    const env = makeEnv({ enqueueMode: mode });
    await env.tick();
    env.observeGet();
    env.fireDownload();
    await env.tick(100);
    assert.equal(env.state.cancels.length, 0, mode);
    assert.equal(env.state.erases.length, 0, mode);
    // A no-reply enqueue waits out the bounded 6s native timeout before
    // recording a skip; the other modes skip immediately.
    if (mode !== 'timeout') {
      const last = (env.stored.recentSkips || []).slice(-1)[0];
      assert.ok(last, mode);
      assert.deepEqual(Object.keys(last).sort(), ['reason', 'time']);
      assert.equal(last.reason, 'NATIVE_ERROR', mode);
    }
    assert.equal(env.state.fetchCalls, 0);
  }
});

test('native enqueue timeout leaves the browser alone and records a TIMEOUT skip', async () => {
  const env = makeEnv({ enqueueMode: 'timeout' });
  await env.tick();
  env.observeGet();
  env.fireDownload();
  await env.tick(6300); // bounded 6s native timeout
  assert.equal(env.state.cancels.length, 0);
  assert.equal(enqueues(env).length, 1);
  const last = (env.stored.recentSkips || []).slice(-1)[0];
  assert.ok(last);
  assert.equal(last.reason, 'TIMEOUT');
  assert.deepEqual(Object.keys(last).sort(), ['reason', 'time']);
});

test('no observed evidence means no enqueue and a safe skip', async () => {
  const env = makeEnv();
  await env.tick();
  env.fireDownload(); // no onSendHeaders/onHeadersReceived
  await env.tick(100);
  assert.equal(enqueues(env).length, 0);
  assert.equal(env.state.cancels.length, 0);
  assert.equal((env.stored.recentSkips || []).slice(-1)[0].reason, 'NO_EVIDENCE');
});

test('size handoff prefers auto bytes, then Content-Range, then Content-Length, rejecting -1', async () => {
  const cases = [
    { download: { totalBytes: 9000, fileSize: -1 },
      headers: [{ name: 'Content-Length', value: '4321' }], expect: 9000 },
    { download: { totalBytes: -1, fileSize: 9000 },
      headers: [{ name: 'Content-Length', value: '4321' }], expect: 9000 },
    { download: { totalBytes: -1, fileSize: -1 },
      headers: [{ name: 'Content-Range', value: 'bytes 0-99/777' },
                { name: 'Content-Length', value: '100' }], expect: 777 },
    { download: { totalBytes: -1, fileSize: -1 },
      headers: [{ name: 'Content-Length', value: '-1' }], expect: null }
  ];
  for (const c of cases) {
    const env = makeEnv();
    await env.tick();
    env.observeGet({ headers: c.headers });
    env.fireDownload(c.download);
    await env.tick(100);
    const enq = enqueues(env)[0];
    assert.ok(enq);
    if (c.expect == null) {
      assert.equal(Object.prototype.hasOwnProperty.call(enq, 'fileSize'), false);
    } else {
      assert.equal(enq.fileSize, c.expect);
      assert.equal(enq.sizeKind, 'EXACT');
    }
  }
});

test('concurrent probes with different URL sets do not collide in-flight', async () => {
  const env = makeEnv();
  await env.tick();
  const a = 'https://a.test/1';
  const b = 'https://b.test/22';
  const [ra, rb] = await Promise.all([
    env.context.postToApp('probe', { urls: [a] }),
    env.context.postToApp('probe', { urls: [b] })
  ]);
  assert.ok(ra.ok && rb.ok);
  assert.deepEqual(Object.keys(ra.sizes), [a]);
  assert.deepEqual(Object.keys(rb.sizes), [b]);
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'probe').length, 2);
});

test('bulk results stay indexed to original items and count means accepted jobs', async () => {
  const env = makeEnv();
  await env.tick();
  const result = await env.context.bulkEnqueue([
    { url: 'https://x.test/1', filename: 'one.bin', fileSize: 100, sizeKind: 'UNKNOWN' },
    { url: 'javascript:void(0)', filename: 'bad.bin' },
    { url: 'https://x.test/3', filename: 'three.bin' }
  ], 'https://x.test/page', 'Page');

  assert.equal(result.results.length, 3);
  assert.deepEqual(result.results.map((r) => r.ok), [true, false, true]);
  assert.equal(result.results[1].filename, 'bad.bin');
  assert.equal(result.results[1].error, 'unsupported URL');
  assert.deepEqual(result.results.map((r) => r.taskId), ['T1', undefined, 'T2']);
  assert.equal(result.count, 2, 'count must equal persisted successes');
  assert.equal(result.ok, true, 'ok means at least one success');
  assert.equal(enqueues(env).length, 2);
  assert.equal(enqueues(env)[0].sizeKind, 'UNKNOWN');
  // Packaged path never sends the batch frame (unindexed native reply +
  // 256 KiB frame risk); results come from bounded per-item enqueue.
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'batch').length, 0);
});

test('fileInfo reply resolves to the persisted job by taskId', async () => {
  const env = makeEnv();
  await env.tick();
  const res = await env.fireMessage({
    type: 'showFileInfo', url: 'https://site.test/f.bin', title: 'f',
    fileSize: 55, sizeKind: 'EXACT'
  });
  assert.equal(res.ok, true);
  assert.equal(res.download_persisted, true);
  assert.equal(res.taskId, 'persist-1');

  const fis = env.state.nativeRequests.filter((m) => m.action === 'fileInfo');
  assert.equal(fis.length, 1);
  assert.equal(fis[0].fileSize, 55);
  assert.equal(fis[0].sizeKind, 'EXACT');
  // Repeated calls get distinct ids instead of sharing an in-flight entry.
  await Promise.all([
    env.fireMessage({ type: 'showFileInfo', url: 'https://site.test/a.bin' }),
    env.fireMessage({ type: 'showFileInfo', url: 'https://site.test/b.bin' })
  ]);
  const ids = env.state.nativeRequests.filter((m) => m.action === 'fileInfo')
    .map((m) => m.id);
  assert.equal(new Set(ids).size, 3);
});

test('startup/appUrl/status syncs collapse to one native sync; menus are idempotent', async () => {
  const env = makeEnv();
  await env.tick();
  assert.equal(env.state.menusCreated.length, 2);
  assert.equal(env.state.menuRemoveAll, 1);
  env.runtime.onInstalled.fire({ reason: 'install' });
  env.runtime.onStartup.fire();
  await env.tick(30);
  assert.equal(env.state.menusCreated.length, 2);

  const before = env.state.nativeRequests.filter((m) => m.action === 'sync').length;
  await Promise.all([env.context.syncWithApp(), env.context.syncWithApp(), env.context.syncWithApp()]);
  const after = env.state.nativeRequests.filter((m) => m.action === 'sync').length;
  assert.equal(after - before, 1, 'concurrent syncs share one native request');
});

test('a synchronous connect failure uses bounded backoff instead of permanent disable', async () => {
  const env = makeEnv({ connectFailures: 1 });
  await env.tick(); // initialize's sync consumes the one connect exception
  const during = await env.context.nativeRequest('ping', {}, 200);
  assert.equal(during.ok, false);
  await env.tick(1400); // bounded backoff (~1s) elapses
  const after = await env.context.nativeRequest('ping', {}, 500);
  assert.equal(after.ok, true);
});

test('status reports native-host connectivity only, never desktop/GUI state', async () => {
  const env = makeEnv();
  await env.tick();
  const okStatus = await env.fireMessage({ type: 'status' });
  assert.equal(okStatus.connected, true);
  assert.equal(okStatus.hostConnected, true);
  assert.equal(okStatus.scope, 'host');
  assert.equal(Object.prototype.hasOwnProperty.call(okStatus, 'desktopRunning'), false);
  assert.equal(typeof okStatus.counts.queued, 'number');

  const offline = makeEnv({ syncMode: 'fail' });
  await offline.tick();
  const bad = await offline.fireMessage({ type: 'status' });
  assert.equal(bad.connected, false);
  assert.ok(bad.error);
  assert.equal(offline.state.fetchCalls, 0);

  offline.state.syncMode = 'ok';
  const reconnected = await offline.fireMessage({ type: 'reconnect' });
  assert.equal(reconnected.connected, true);
});

test('206 partial responses only take an exact size from a valid Content-Range', async () => {
  const gzip = [{ name: 'Content-Encoding', value: 'gzip' },
                { name: 'Content-Length', value: '4321' }];
  const cases = [
    { name: '206 Content-Length only', status: 206, expect: null,
      headers: [{ name: 'Content-Length', value: '100' }] },
    { name: '206 range without total', status: 206, expect: null,
      headers: [{ name: 'Content-Range', value: 'bytes 0-99' },
                { name: 'content-length', value: '100' }] },
    { name: '206 total smaller than range end', status: 206, expect: null,
      headers: [{ name: 'CONTENT-RANGE', value: 'bytes 0-99/50' }] },
    { name: '206 end before start', status: 206, expect: null,
      headers: [{ name: 'Content-Range', value: 'bytes 90-10/777' }] },
    { name: '206 valid range, uppercase header names', status: 206, expect: 777,
      headers: [{ name: 'CONTENT-RANGE', value: 'bytes 0-99/777' },
                { name: 'Content-Length', value: '100' }] },
    { name: '200 lowercase content-length', status: 200, expect: 4321,
      headers: [{ name: 'content-length', value: '4321' }] },
    { name: '200 compressed content-length', status: 200, expect: null, headers: gzip },
    { name: '200 compressed with reliable totalBytes', status: 200, expect: 9000,
      download: { totalBytes: 9000, fileSize: -1 }, headers: gzip }
  ];
  for (const c of cases) {
    const env = makeEnv();
    await env.tick();
    env.observeGet({ status: c.status, headers: c.headers });
    const watcher = vm.runInContext('RequestWatcher', env.context);
    const rec = watcher.find('https://site.test/file.bin');
    assert.ok(rec, c.name + ': evidence must be stored');
    // The watcher derives sizes from headers alone (no totalBytes), so the
    // compressed+totalBytes case stays sizeless there; the worker then
    // prefers the browser-reported totalBytes for the enqueue DTO.
    assert.strictEqual(rec.size, c.download ? undefined : (c.expect == null ? undefined : c.expect),
      c.name + ': watcher size');
    env.fireDownload(c.download || {});
    await env.tick(100);
    const enq = enqueues(env)[0];
    assert.ok(enq, c.name + ': enqueue sent');
    if (c.expect == null) {
      assert.equal(Object.prototype.hasOwnProperty.call(enq, 'fileSize'), false,
        c.name + ': no partial/compressed size may be sent as the file size');
    } else {
      assert.equal(enq.fileSize, c.expect, c.name);
      assert.equal(enq.sizeKind, 'EXACT', c.name);
    }
    assert.equal(env.state.fetchCalls, 0, c.name);
  }
});

test('a redirect leg Content-Length does not leak into the final response size', async () => {
  const env = makeEnv();
  await env.tick();
  const a = 'https://site.test/start.bin';
  const b = 'https://site.test/final.bin';
  const send = (url) => env.web.onSendHeaders.fire(
    { requestId: 'rr', url, method: 'GET', type: 'main_frame', tabId: 7, frameId: 0, requestHeaders: [] });
  const received = (url, statusCode, responseHeaders) => env.web.onHeadersReceived.fire(
    { requestId: 'rr', url, method: 'GET', type: 'main_frame', tabId: 7, frameId: 0, statusCode, responseHeaders });
  send(a);
  received(a, 302, [{ name: 'Content-Length', value: '111' }]);
  send(b);
  received(b, 200, []);
  const watcher = vm.runInContext('RequestWatcher', env.context);
  const rec = watcher.find(b);
  assert.ok(rec, 'final 2xx evidence stored');
  assert.strictEqual(rec.size, undefined, '302 byte count must not survive as an exact size');
  assert.equal(watcher.find(a), rec, 'redirect origin resolves to the same final evidence');
});

test('cold worker: a download before the initial sync replies still enqueues after it', async () => {
  const env = makeEnv({ syncDelayMs: 200 });
  // Fire before the startup sync reply lands (the P0 cold-worker race).
  env.observeGet();
  env.fireDownload();
  await env.tick(40);
  assert.equal(enqueues(env).length, 0, 'handler must join the bounded sync, not fail DISABLED');
  await env.tick(500);
  assert.equal(enqueues(env).length, 1, 'enqueue after sync completes');
  assert.deepEqual(env.state.cancels, [42]);
  assert.equal(env.state.fetchCalls, 0);
});

test('cold worker offline fails open and the user toggle skips before any sync', async () => {
  const off = makeEnv({ syncDelayMs: 120, syncMode: 'fail' });
  off.observeGet();
  off.fireDownload();
  await off.tick(600);
  assert.equal(enqueues(off).length, 0);
  assert.equal(off.state.cancels.length, 0, 'browser download left alone when offline');
  assert.equal((off.stored.recentSkips || []).slice(-1)[0].reason, 'DISABLED');

  const toggled = makeEnv({ syncDelayMs: 200, stored: { captureDownloads: false } });
  toggled.observeGet();
  toggled.fireDownload();
  await toggled.tick(40); // well before the 200ms sync reply
  const skips = toggled.stored.recentSkips || [];
  assert.ok(skips.some((s) => s.reason === 'DISABLED'),
    'toggle-off must skip immediately, without waiting for network sync');
  await toggled.tick(400);
  assert.equal(enqueues(toggled).length, 0);
  assert.equal(toggled.state.cancels.length, 0);
});

test('provesPersistedJob accepts both prompt and bypass task-id acks', async () => {
  const env = makeEnv();
  await env.tick();
  const proves = vm.runInContext('provesPersistedJob', env.context);
  assert.equal(proves({
    ok: true, taskId: '7', accepted_for_display: true,
    download_persisted: true, prompt_required: true
  }), true);
  assert.equal(proves({
    ok: true, taskId: '8', accepted_for_display: false, download_persisted: true
  }), true);
  assert.equal(proves({ ok: true, taskId: '9' }), true);
  assert.equal(proves({
    ok: true, taskId: '10', accepted_for_display: true,
    download_persisted: false, prompt_required: true
  }), false);
  assert.equal(proves({ ok: true, accepted_for_display: true,
                        download_persisted: true, prompt_required: true }), false);
});

test('packaged generic enqueue ack is not a manual or bulk success', async () => {
  for (const mode of ['generic', 'displayOnly']) {
    const env = makeEnv({ enqueueMode: mode });
    await env.tick();
    const manual = await env.fireMessage(
      { type: 'download', url: 'https://site.test/manual.bin', title: 'manual' },
      { tab: { id: 7, url: 'https://site.test/page' } });
    assert.equal(manual.ok, false, mode + ': manual enqueue requires a persisted ack');
    const bulk = await env.context.bulkEnqueue(
      [{ url: 'https://x.test/1', filename: 'one.bin' }], 'https://x.test/page', 'Page');
    assert.equal(bulk.ok, false, mode);
    assert.equal(bulk.count, 0, mode + ': generic acks never count as accepted');
    assert.deepEqual(bulk.results.map((r) => r.ok), [false], mode);
    assert.equal(env.state.fetchCalls, 0, mode);
    await env.tick(30);
    const recent = env.stored.recentCaptures || [];
    assert.ok(recent.length && recent.every((r) => r.ok === false),
      mode + ': capture ring must not show generic acks as ok: ' + JSON.stringify(recent));
  }
});

test('packaged bulk with large cookies enqueues per item, never one batch frame', async () => {
  const env = makeEnv({ largeCookieBytes: 40000 });
  await env.tick();
  const items = Array.from({ length: 12 }, (_, i) =>
    ({ url: 'https://x.test/f' + i + '.bin', filename: 'f' + i + '.bin' }));
  const result = await env.context.bulkEnqueue(items, 'https://x.test/page', 'Page');
  assert.equal(result.ok, true);
  assert.equal(result.count, 12);
  assert.equal(result.results.length, 12);
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'batch').length, 0,
    'no 200-item batch frame may be sent on the packaged path');
  const enq = enqueues(env);
  assert.equal(enq.length, 12);
  assert.equal(new Set(enq.map((m) => m.captureId)).size, 12, 'unique captureId per item');
  for (const m of enq) {
    const frame = JSON.stringify(m).length;
    assert.ok(frame > 40000, 'large cookie actually carried, frame=' + frame);
    assert.ok(frame < 256 * 1024, 'per-item frame must fit the native limit, frame=' + frame);
  }
});

test('context menus wait for delayed removeAll and are created at most once', async () => {
  const env = makeEnv({
    removeAllDelayMs: 80,
    existingMenuIds: ['mydm-download', 'mydm-grab-all']
  });
  // initialize() already started removal during load; extra lifecycle
  // events during the removal window must not start a second sequence.
  env.runtime.onInstalled.fire({ reason: 'update' });
  env.runtime.onStartup.fire();
  await env.tick(30);
  assert.equal(env.state.menuRemoveAll, 1);
  assert.equal(env.state.menusCreated.length, 0, 'no creation before removal completes');
  await env.tick(250);
  assert.deepEqual(env.state.createErrors, [], 'no duplicate-id creation attempts');
  assert.equal(env.state.menusCreated.length, 2);
  assert.equal(env.state.menuRemoveAll, 1, 'removal runs at most once per worker');
});

test('legacy repo sync falls back to HTTP; the packaged sync never does', async () => {
  const legacy = makeEnv({ packaged: false, syncMode: 'fail', httpSyncOk: true });
  await legacy.tick(150);
  assert.ok(legacy.state.fetchCalls > 0, 'legacy build must attempt the HTTP sync fallback');
  const legacyPolicy = await legacy.context.getPolicy();
  assert.equal(legacyPolicy.connected, true, 'legacy policy connected via HTTP fallback');

  const packaged = makeEnv({ syncMode: 'fail' });
  await packaged.tick(150);
  assert.equal(packaged.state.fetchCalls, 0, 'packaged build must never fall back to HTTP');
  const packagedPolicy = await packaged.context.getPolicy();
  assert.equal(packagedPolicy.connected, false);
});

test('HLS bridge rejects oversized playlists and keeps native frames under the limit', async () => {
  const big = makeEnv();
  await big.tick();
  big.observeGet({ url: 'https://site.test/master.m3u8' });
  await big.fireMessage(
    { type: 'hlsBody', tabId: 7, url: 'https://site.test/master.m3u8',
      body: '#EXTM3U\n' + 'x'.repeat(200 * 1024) },
    { tab: { id: 7 } });
  await big.tick(80);
  assert.equal(
    big.state.nativeRequests.filter((m) => m.action === 'media' || m.action === 'enqueue').length, 0,
    'oversized (or capped-partial) playlists are rejected, never relayed');

  const ok = makeEnv();
  await ok.tick();
  ok.observeGet({ url: 'https://site.test/master.m3u8' });
  const body = '#EXTM3U\n' + '#EXTINF:4.0,\nseg1.ts\n'.repeat(3000);
  assert.ok(body.length < 128 * 1024, 'fixture body within the bridge limit');
  await ok.fireMessage(
    { type: 'hlsBody', tabId: 7, url: 'https://site.test/master.m3u8', body },
    { tab: { id: 7 } });
  await ok.tick(120);
  const media = ok.state.nativeRequests.filter((m) => m.action === 'media');
  assert.equal(media.length, 1, 'in-limit playlist pairs with the observed response');
  assert.equal(Object.prototype.hasOwnProperty.call(media[0], 'fileSize'), false,
    'a manifest capture never carries a complete-media fileSize');
  for (const m of ok.state.nativeRequests) {
    assert.ok(Buffer.byteLength(JSON.stringify(m), 'utf8') < 256 * 1024,
      'every native frame must fit the 256 KiB host limit (in JSON bytes, not chars)');
  }
});

test('DASH bodies are sniffed by <MPD prefix regardless of URL or MIME', async () => {
  const env = makeEnv();
  await env.tick();
  // Plain .php URL: only the body prefix identifies this as a manifest.
  const url = 'https://site.test/stream.php?id=1';
  env.observeGet({ url });
  const mpd = '<?xml version="1.0"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" ' +
    'type="static"><Period><AdaptationSet mimeType="video/mp4">' +
    '<Representation id="v" bandwidth="1000"><BaseURL>v.mp4</BaseURL>' +
    '</Representation></AdaptationSet></Period></MPD>';
  await env.fireMessage({ type: 'hlsBody', tabId: 7, url, body: mpd },
    { tab: { id: 7 } });
  await env.tick(120);
  const media = env.state.nativeRequests.filter((m) => m.action === 'media');
  assert.equal(media.length, 1, 'DASH body must reach the media action');
  assert.equal(media[0].manifestBody, mpd);
  assert.equal(media[0].mimeType, 'application/dash+xml');
  assert.ok(Buffer.byteLength(JSON.stringify(media[0]), 'utf8') < 256 * 1024);
});

test('a truncated MPD body is never relayed', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://site.test/manifest.mpd';
  env.observeGet({ url });
  const huge = '<MPD>' + '<Period>'.repeat(40 * 1024); // well over 128 KiB
  assert.ok(Buffer.byteLength(JSON.stringify(huge), 'utf8') > 128 * 1024);
  await env.fireMessage({ type: 'hlsBody', tabId: 7, url, body: huge },
    { tab: { id: 7 } });
  await env.tick(80);
  assert.equal(
    env.state.nativeRequests.filter((m) => m.action === 'media' || m.action === 'enqueue').length,
    0, 'oversized MPD bodies are dropped whole, never truncated');
});

test('escape-heavy and multibyte HLS bodies are rejected by serialized byte budget', async () => {
  const cases = [
    { name: 'control-char escapes', filler: '\u0001'.repeat(40000) },
    { name: 'emoji multibyte', filler: '\u{1F600}'.repeat(40000) },
    { name: 'quote escapes', filler: '"'.repeat(80000) }
  ];
  for (const c of cases) {
    const body = '#EXTM3U\n' + c.filler;
    // Fixture sanity: char/UTF-8 size alone understates the JSON frame.
    const jsonBytes = Buffer.byteLength(JSON.stringify(body), 'utf8');
    assert.ok(jsonBytes > 128 * 1024, c.name + ': fixture JSON bytes=' + jsonBytes);
    const env = makeEnv();
    await env.tick();
    env.observeGet({ url: 'https://site.test/master.m3u8' });
    await env.fireMessage(
      { type: 'hlsBody', tabId: 7, url: 'https://site.test/master.m3u8', body },
      { tab: { id: 7 } });
    await env.tick(80);
    assert.equal(
      env.state.nativeRequests.filter((m) => m.action === 'media' || m.action === 'enqueue').length, 0,
      c.name + ': oversized-in-JSON-bytes playlist must be rejected whole, never truncated/sent');
    for (const m of env.state.nativeRequests) {
      assert.ok(Buffer.byteLength(JSON.stringify(m), 'utf8') < 256 * 1024,
        c.name + ': no posted frame may approach the host byte limit');
    }
  }

  // Non-ASCII content well within budget still relays intact.
  const env = makeEnv();
  await env.tick();
  env.observeGet({ url: 'https://site.test/master.m3u8' });
  const body = '#EXTM3U\n' + 'é-seg.ts\n'.repeat(2000);
  assert.ok(Buffer.byteLength(JSON.stringify(body), 'utf8') < 128 * 1024);
  await env.fireMessage(
    { type: 'hlsBody', tabId: 7, url: 'https://site.test/master.m3u8', body },
    { tab: { id: 7 } });
  await env.tick(120);
  const media = env.state.nativeRequests.filter((m) => m.action === 'media');
  assert.equal(media.length, 1, 'in-budget multibyte playlist relays');
  assert.equal(media[0].manifestBody, body, 'body relayed complete, never truncated');
  assert.ok(Buffer.byteLength(JSON.stringify(media[0]), 'utf8') < 256 * 1024);
});

test('oversized native frames are refused before posting (huge cookies)', async () => {
  const env = makeEnv({ largeCookieBytes: 300000 });
  await env.tick();
  const manual = await env.fireMessage(
    { type: 'download', url: 'https://site.test/manual.bin', title: 'manual' },
    { tab: { id: 7, url: 'https://site.test/page' } });
  assert.equal(manual.ok, false, 'oversized frame must fail cleanly, not reach the host');
  assert.equal(enqueues(env).length, 0, 'nothing was posted to the native port');
  assert.equal(env.state.fetchCalls, 0);
  for (const m of env.state.nativeRequests) {
    assert.ok(Buffer.byteLength(JSON.stringify(m), 'utf8') < 256 * 1024);
  }
});

test('browser captures refuse non-public literals and keep the browser download', async () => {
  const nonPublic = [
    'http://127.0.0.1:8765/file.bin',
    'http://localhost/file.bin',
    'http://192.168.1.20/file.bin',
    'http://10.0.0.5/file.bin',
    'http://172.16.0.9/file.bin',
    'http://169.254.1.1/file.bin',
    'http://[::1]/file.bin',
    'http://[fe80::1]/file.bin',
    'http://[fd00::1]/file.bin',
    'http://[::ffff:127.0.0.1]/file.bin',
    'http://printer.local/file.bin'
  ];
  for (const url of nonPublic) {
    const env = makeEnv();
    await env.tick();
    env.observeGet({ url });
    env.fireDownload({ url, finalUrl: url });
    await env.tick(100);
    assert.equal(enqueues(env).length, 0, url + ': must never enqueue');
    assert.equal(env.state.cancels.length, 0, url + ': browser download must be left alone');
    assert.equal((env.stored.recentSkips || []).slice(-1)[0].reason, 'BLOCKED', url);
    assert.equal(env.state.fetchCalls, 0, url);
  }
});

test('explicit browser UI refuses non-public literals on every capture path', async () => {
  const env = makeEnv();
  await env.tick();
  for (const url of ['http://127.0.0.1/file.bin', 'http://localhost/file.bin',
                     'http://192.168.0.2/file.bin', 'http://[::1]/file.bin']) {
    const manual = await env.fireMessage(
      { type: 'download', url, title: 'x' }, { tab: { id: 7, url: 'https://site.test/page' } });
    assert.equal(manual.ok, false, url + ': manual enqueue refused');
    assert.match(manual.error || '', /non-public/, url);
    const fi = await env.fireMessage({ type: 'showFileInfo', url, title: 'x' });
    assert.equal(fi.ok, false, url + ': showFileInfo refused');
  }
  assert.equal(enqueues(env).length, 0, 'no manual enqueue frame sent');
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'fileInfo').length, 0);

  // Bulk: private items fail in place, public items still enqueue in order.
  const bulk = await env.context.bulkEnqueue([
    { url: 'https://x.test/ok.bin', filename: 'ok.bin' },
    { url: 'http://127.0.0.1/secret.bin', filename: 'secret.bin' },
    { url: 'http://[::1]/secret2.bin', filename: 'secret2.bin' }
  ], 'https://x.test/page', 'Page');
  assert.deepEqual(bulk.results.map((r) => r.ok), [true, false, false]);
  assert.equal(bulk.results[1].error, 'blocked non-public host');
  assert.equal(bulk.results[2].error, 'blocked non-public host');
  assert.equal(bulk.count, 1);
  assert.equal(enqueues(env).length, 1);
  assert.equal(env.state.fetchCalls, 0);
});

test('probe/stream requests never carry non-public literals; public IP literals still work', async () => {
  const env = makeEnv();
  await env.tick();
  const probe = await env.fireMessage({
    type: 'probeSizes',
    urls: ['https://cdn.test/a.mp4', 'http://127.0.0.1/b.mp4', 'http://192.168.1.1/c.mp4']
  });
  assert.equal(probe.ok, true);
  assert.deepEqual(Object.keys(probe.sizes), ['https://cdn.test/a.mp4'],
    'only the public probe URL reaches the host');
  const probeRequests = env.state.nativeRequests.filter((m) => m.action === 'probe');
  assert.equal(probeRequests.length, 1);
  assert.deepEqual(probeRequests[0].urls, ['https://cdn.test/a.mp4']);

  const streams = await env.fireMessage({
    type: 'streamSizes', url: 'http://10.1.2.3/master.m3u8'
  });
  assert.equal(streams.ok, false);
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'streamSizes').length, 0);

  // HLS pairing refuses a private-literal playlist even with observed evidence.
  env.observeGet({ url: 'http://127.0.0.1/master.m3u8' });
  await env.fireMessage(
    { type: 'hlsBody', tabId: 7, url: 'http://127.0.0.1/master.m3u8', body: '#EXTM3U\n#EXTINF:1,\nx.ts\n' },
    { tab: { id: 7 } });
  await env.tick(80);
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'media').length, 0);

  // A public IP literal is still a legitimate browser capture target.
  const manual = await env.fireMessage(
    { type: 'download', url: 'http://8.8.8.8/file.bin', title: 'x' },
    { tab: { id: 7, url: 'https://site.test/page' } });
  assert.equal(manual.ok, true, 'public IP literals are allowed');
  assert.equal(enqueues(env).length, 1);
  assert.equal(env.state.fetchCalls, 0);
});

test('policy blocked_url wildcards are anchored, case-insensitive and regex-safe', async () => {
  const env = makeEnv();
  const pol = (urls) => ({ blocked_sites: [], blocked_urls: urls });
  assert.equal(env.context.isBlocked('https://bad.test/x', pol(['*://BAD.TEST/*'])), true,
    'wildcard URL pattern is case-insensitive');
  assert.equal(env.context.isBlocked('https://notbad.test/x', pol(['*://bad.test/*'])), false,
    'anchored wildcard does not match a longer host');
  assert.equal(env.context.isBlocked('https://x.test/aaab', pol(['https://x.test/a+*'])), false,
    'regex metacharacters in a pattern stay literal');
  assert.equal(env.context.isBlocked('https://x.test/a+b', pol(['https://x.test/a+*'])), true);
  assert.equal(env.context.isBlocked('https://x.test/?token=abc', pol(['token=abc'])), true,
    'plain patterns keep literal substring behavior');
  assert.equal(env.context.isBlocked('https://x.test/x', pol([''])), false,
    'empty pattern matches nothing');
  assert.equal(env.context.isBlocked('https://x.test/x', pol(['*'])), true);
});

test('allowed_extensions wildcards allow R0*/R1* without false positives', async () => {
  const env = makeEnv();
  const allowed = ['R0*', 'r1?', 'mp4'];
  assert.equal(env.context.allowedByExtension('file.r01', '', allowed), true);
  assert.equal(env.context.allowedByExtension('', 'https://x.test/FILE.R12', allowed), true);
  assert.equal(env.context.allowedByExtension('file.mp4', '', allowed), true);
  assert.equal(env.context.allowedByExtension('file.r2', '', allowed), false);
  assert.equal(env.context.allowedByExtension('file.xr01', '', allowed), false,
    'wildcard is anchored at the extension start');
  assert.equal(env.context.allowedByExtension('file.r123', '', ['R1?']), false,
    '? matches exactly one character');
  assert.equal(env.context.allowedByExtension('file.bin', '', ['']), false,
    'empty extension pattern matches nothing');
  assert.equal(env.context.allowedByExtension('file.bin', '', []), true);
});

test('automatic capture honours wildcard blocked_urls and leaves the download alone', async () => {
  const env = makeEnv();
  await env.tick();
  await env.context.savePolicy({ blocked_urls: ['*://site.test/file*'] });
  env.observeGet({ url: 'https://site.test/file.bin' });
  env.fireDownload({ url: 'https://site.test/file.bin', finalUrl: 'https://site.test/file.bin' });
  await env.tick(100);
  assert.equal(enqueues(env).length, 0);
  assert.equal(env.state.cancels.length, 0);
  assert.equal((env.stored.recentSkips || []).slice(-1)[0].reason, 'BLOCKED');
});

function observeChain(env, requestId, originUrl, finalUrl, type, headers, contentType) {
  env.web.onSendHeaders.fire({ requestId, url: originUrl, method: 'GET', type,
    tabId: 7, frameId: 0, requestHeaders: headers || [] });
  env.web.onHeadersReceived.fire({ requestId, url: originUrl, method: 'GET', type,
    tabId: 7, frameId: 0, statusCode: 302, responseHeaders: [] });
  env.web.onSendHeaders.fire({ requestId, url: finalUrl, method: 'GET', type,
    tabId: 7, frameId: 0, requestHeaders: headers || [] });
  env.web.onHeadersReceived.fire({ requestId, url: finalUrl, method: 'GET', type,
    tabId: 7, frameId: 0, statusCode: 200,
    responseHeaders: [{ name: 'Content-Type', value: contentType || 'video/mp4' }] });
}

test('media and xmlhttprequest requests are observed; partial Range is never replayed', async () => {
  const env = makeEnv();
  await env.tick();
  const watcher = vm.runInContext('RequestWatcher', env.context);
  for (const type of ['media', 'xmlhttprequest']) {
    const url = 'https://site.test/' + type + '/4687.mp4';
    observeChain(env, 'w-' + type, url, url, type, [
      { name: 'Range', value: 'bytes=5000000-' },
      { name: 'User-Agent', value: 'Browser/1' },
      { name: 'Referer', value: 'https://site.test/watch/4687' }
    ]);
    const rec = watcher.find(url);
    assert.ok(rec, type + ' must be recorded by the watcher');
    assert.equal(rec.requestHeaders.Range, undefined,
      'a captured partial Range must never be replayed');
    assert.equal(rec.requestHeaders['User-Agent'], 'Browser/1');
    assert.equal(rec.requestHeaders.Referer, 'https://site.test/watch/4687');
  }
});

test('observed DTO path strips Range before enqueue', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://site.test/file.bin';
  env.web.onSendHeaders.fire({ requestId: 'r-range', url, method: 'GET',
    type: 'main_frame', tabId: 7, frameId: 0,
    requestHeaders: [{ name: 'Range', value: 'bytes=5000000-' },
                     { name: 'If-Range', value: '"v1"' },
                     { name: 'User-Agent', value: 'Browser/1' }] });
  env.web.onHeadersReceived.fire({ requestId: 'r-range', url, method: 'GET',
    type: 'main_frame', tabId: 7, frameId: 0, statusCode: 200, responseHeaders: [] });
  env.fireDownload({ url, finalUrl: url });
  await env.tick(100);
  const dto = enqueues(env)[0];
  assert.ok(dto, 'observed capture must be enqueued');
  assert.equal(dto.requestHeaders.Range, undefined);
  assert.equal(dto.requestHeaders['If-Range'], undefined);
  assert.equal(dto.requestHeaders['User-Agent'], 'Browser/1');
});

test('bulkEnqueue uses observed evidence and keeps the original URL durable', async () => {
  const env = makeEnv();
  await env.tick();
  const originUrl = 'https://site.test/get_file/1/hash/4687/4687.mp4/';
  const finalUrl = 'https://cdn.site.test/remote_control.php?time=1&file=4687.mp4';
  observeChain(env, 'bulk-kvs', originUrl, finalUrl, 'media', [
    { name: 'User-Agent', value: 'Browser/1' },
    { name: 'Referer', value: 'https://site.test/watch/4687' },
    { name: 'Cookie', value: 'session=abc' }
  ]);
  const result = await env.context.bulkEnqueue(
    [{ url: originUrl, filename: '4687.mp4', fileSize: 1234 }],
    'https://site.test/watch/4687', 'Watch 4687');
  assert.equal(result.count, 1);
  const dto = enqueues(env)[0];
  assert.ok(dto);
  assert.equal(dto.url, originUrl, 'durable get_file URL stays the job URL');
  assert.equal(dto.finalUrl, finalUrl, 'signed URL is only a hint');
  assert.equal(dto.observed, true);
  assert.equal(dto.manual, false);
  assert.equal(dto.cookies, 'session=abc');
  assert.equal(dto.requestHeaders['User-Agent'], 'Browser/1');
  assert.equal(dto.requestHeaders.Referer, 'https://site.test/watch/4687');
});

test('origin-leg headers and cookies survive a redirect chain', async () => {
  const env = makeEnv();
  await env.tick();
  const watcher = vm.runInContext('RequestWatcher', env.context);
  const origin = 'https://site.test/get_file/1/hash/4687/4687.mp4';
  const final = 'https://cdn.site.test/remote_control.php?file=4687.mp4&acctoken=x';
  const headers = (referer, cookie) => [
    { name: 'Referer', value: referer }, { name: 'User-Agent', value: 'Browser/1' },
    { name: 'Cookie', value: cookie }];
  env.web.onSendHeaders.fire({ requestId: 'chain', url: origin, method: 'GET',
    type: 'media', tabId: 7, frameId: 0,
    requestHeaders: headers('https://site.test/watch/4687', 'origin=1') });
  env.web.onHeadersReceived.fire({ requestId: 'chain', url: origin, method: 'GET',
    type: 'media', tabId: 7, frameId: 0, statusCode: 302, responseHeaders: [] });
  env.web.onSendHeaders.fire({ requestId: 'chain', url: final, method: 'GET',
    type: 'media', tabId: 7, frameId: 0,
    requestHeaders: headers('https://cdn.site.test/', 'cdn=2') });
  env.web.onHeadersReceived.fire({ requestId: 'chain', url: final, method: 'GET',
    type: 'media', tabId: 7, frameId: 0, statusCode: 200,
    responseHeaders: [{ name: 'Content-Type', value: 'video/mp4' }] });
  const rec = watcher.find(final);
  assert.ok(rec);
  assert.equal(rec.requestHeaders.Referer, 'https://cdn.site.test/',
    'last-leg headers are unchanged');
  assert.equal(rec.cookies, 'cdn=2');
  assert.equal(rec.originRequestHeaders.Referer, 'https://site.test/watch/4687',
    'first-leg headers are kept separately');
  assert.equal(rec.originCookies, 'origin=1');
});

test('mediaDetected forwards the watcher originUrl', async () => {
  const env = makeEnv();
  await env.tick();
  const sent = [];
  env.chrome.tabs.sendMessage = async (tabId, msg) => { sent.push({ tabId, msg }); };
  const originUrl = 'https://site.test/get_file/1/hash/4687/master.m3u8/';
  const finalUrl = 'https://cdn.site.test/hls/master.m3u8';
  observeChain(env, 'detect-kvs', originUrl, finalUrl, 'media', [],
    'application/vnd.apple.mpegurl');
  await env.tick(50);
  const detected = sent.filter((s) => s.msg && s.msg.type === 'mediaDetected');
  assert.ok(detected.length > 0, 'a media response must notify content.js');
  assert.equal(detected[0].msg.url, finalUrl);
  assert.equal(detected[0].msg.originUrl, originUrl);
});

test('manifest-looking captures are sent as media, never plain enqueue', async () => {
  const env = makeEnv();
  await env.tick();
  const manifests = [
    { url: 'https://site.test/master.m3u8', filename: 'master.m3u8' },
    { url: 'https://site.test/stream', mimeType: 'application/dash+xml' },
    { url: 'https://site.test/playlist', mimeType: 'application/vnd.apple.mpegurl' }
  ];
  const result = await env.context.bulkEnqueue(manifests,
    'https://site.test/page', 'Page');
  assert.equal(result.count, 3);
  const sent = env.state.nativeRequests.filter((m) =>
    m.action === 'media' || m.action === 'enqueue');
  assert.equal(sent.length, 3);
  assert.ok(sent.every((m) => m.action === 'media'),
    'manifests must go straight to the media action');
});

test('a progressive signed video with no manifest still notifies content.js', async () => {
  const env = makeEnv();
  await env.tick();
  const sent = [];
  env.chrome.tabs.sendMessage = async (tabId, msg) => { sent.push({ tabId, msg }); };
  const url = 'https://cdn.site.test/remote_control.php?file=4687.mp4&acctoken=abc';
  observeChain(env, 'progressive', url, url, 'media', [], 'video/mp4');
  await env.tick(60);
  const detected = sent.filter((s) => s.msg && s.msg.type === 'mediaDetected');
  assert.equal(detected.length, 1, 'no manifest pair must not drop the video');
  assert.equal(detected[0].msg.url, url);
  assert.equal(detected[0].msg.manifestUrl, undefined);
  assert.equal(detected[0].msg.segmentCount, 0);
});

test('MEDIA_EXT accepts a signed link with &token right after the extension', async () => {
  const env = makeEnv();
  await env.tick();
  const signed = 'https://cdn.site.test/remote_control.php?file=4687.mp4&acctoken=abc';
  assert.equal(vm.runInContext(`viableMedia(${JSON.stringify(signed)}, '')`, env.context),
    true, 'query after the extension must still look like media');
  assert.equal(vm.runInContext("viableMedia('https://cdn.site.test/remote_control.php?file=4687.mp4&acctoken=abc', 'video/mp4')", env.context), true);
});

test('bulk observed DTO forwards response headers (Content-Disposition)', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://cdn.site.test/media.mp4';
  env.web.onSendHeaders.fire({ requestId: 'cd-1', url, method: 'GET',
    type: 'media', tabId: 7, frameId: 0, requestHeaders: [] });
  env.web.onHeadersReceived.fire({ requestId: 'cd-1', url, method: 'GET',
    type: 'media', tabId: 7, frameId: 0, statusCode: 200,
    responseHeaders: [{ name: 'Content-Type', value: 'video/mp4' },
                      { name: 'Content-Disposition',
                        value: 'attachment; filename="Claudy ASMR - Massage.mp4"' }] });
  await env.context.bulkEnqueue([{ url, filename: '' }],
    'https://site.test/watch/1', 'Claudy ASMR - Massage');
  const dto = enqueues(env)[0];
  assert.ok(dto);
  assert.equal(dto.responseHeaders['Content-Disposition'],
    'attachment; filename="Claudy ASMR - Massage.mp4"');
});

test('showFileInfo attaches observed evidence and keeps the durable URL', async () => {
  const env = makeEnv();
  await env.tick();
  const durable = 'https://site.test/get_file/0/tokenhash.mp4/?v-acctoken=abc';
  const signed = 'https://cdn.site.test/remote_control.php?file=otherhash.mp4&acctoken=xyz';
  // Browser chain: durable origin leg (302), then the signed CDN leg (206
  // with an exact Content-Range total and an opaque disposition name).
  env.web.onSendHeaders.fire({ requestId: 'fi-1', url: durable, method: 'GET',
    type: 'media', tabId: 7, frameId: 0,
    requestHeaders: [{ name: 'Referer', value: 'https://site.test/watch/1' },
                     { name: 'Cookie', value: 'session=abc' }] });
  env.web.onHeadersReceived.fire({ requestId: 'fi-1', url: durable, method: 'GET',
    type: 'media', tabId: 7, frameId: 0, statusCode: 302,
    responseHeaders: [{ name: 'Location', value: signed }] });
  env.web.onSendHeaders.fire({ requestId: 'fi-1', url: signed, method: 'GET',
    type: 'media', tabId: 7, frameId: 0,
    requestHeaders: [{ name: 'Cookie', value: 'cdn=1' }] });
  env.web.onHeadersReceived.fire({ requestId: 'fi-1', url: signed, method: 'GET',
    type: 'media', tabId: 7, frameId: 0, statusCode: 206,
    responseHeaders: [{ name: 'Content-Type', value: 'video/mp4' },
                      { name: 'Content-Range', value: 'bytes 0-1023/6291456' },
                      { name: 'Content-Disposition',
                        value: 'inline; filename="1562c64d7683cde45e184d37701758a3c0119.mp4"' }] });
  const resp = await env.fireMessage({
    type: 'showFileInfo', url: durable, title: 'Some Title | Extra',
    mime: 'video/mp4', pageUrl: 'https://site.test/watch/1'
  }, { tab: { id: 7, title: 'Some Title | Extra' } });
  assert.equal(resp.ok, true);
  const fi = env.state.nativeRequests.filter((m) => m.action === 'fileInfo')[0];
  assert.ok(fi);
  // Durable URL stays the job URL; the signed target is only a hint.
  assert.equal(fi.url, durable);
  assert.equal(fi.finalUrl, signed);
  // Origin-leg evidence (first leg) is forwarded, not the CDN leg's.
  assert.equal(fi.originRequestHeaders.Referer, 'https://site.test/watch/1');
  assert.equal(fi.originCookies, 'session=abc');
  assert.equal(fi.responseHeaders['Content-Disposition'],
    'inline; filename="1562c64d7683cde45e184d37701758a3c0119.mp4"');
  // Exact size from the 206 Content-Range total.
  assert.equal(fi.fileSize, 6291456);
  assert.equal(fi.sizeKind, 'EXACT');
  // The observed Content-Disposition name is an opaque hex token; the media
  // capture uses the human tab title plus the real extension instead.
  assert.equal(fi.filename, 'Some Title - Extra.mp4');
  assert.equal(fi.tabTitle, 'Some Title | Extra');
  // Deterministic idempotency key for retries and double clicks.
  assert.match(fi.captureId, /^mydm-fi-[0-9a-z]+$/);
});

test('content candidates merge by originUrl into one video entry', () => {
  const start = CONTENT.indexOf('  // A candidate is keyed by its durable URL');
  const end = CONTENT.indexOf('  /* IDM-style floating button', start);
  assert.ok(start >= 0 && end > start, 'candidate helpers must be locatable');
  const helpers = CONTENT.slice(start, end);
  const makeCandidates = () => {
    const ctx = vm.createContext({
      URL,
      location: { href: 'https://site.test/watch/4687' },
      detectEnabled: true,
      CANDIDATE_CAP: 200,
      candidates: new Map(),
      originKeys: new Map(),
      activeMedia: null,
      hasRuntime: () => false,
      scheduleRender() {},
      looksLikeMedia: (u) => /\.(mp4|m3u8)(\/|\?|#|$)/i.test(u),
      isManifestMime: (m) => /mpegurl|dash\+xml/i.test(String(m || '')),
      isDocumentMime: () => false,
      guessMime: () => '',
      isSegmentUrl: () => false,
      docTitle: () => 'Page'
    });
    vm.runInContext(helpers, ctx, { filename: 'content-candidates.js' });
    return ctx;
  };
  const originUrl = 'https://site.test/get_file/1/hash/4687/4687.mp4/';
  const finalUrl = 'https://cdn.site.test/remote_control.php?file=4687.mp4';

  // Observed final URL arrives first with its origin alias.
  let ctx = makeCandidates();
  ctx.addCandidate(finalUrl, 'Page', 'video/mp4', null, originUrl);
  ctx.addCandidate(originUrl, 'Page', 'video/mp4', null, originUrl);
  assert.equal(ctx.candidates.size, 1, 'one entry per video');
  assert.deepEqual([...ctx.candidates.keys()], [originUrl]);
  assert.equal(ctx.candidates.get(originUrl).finalUrl, finalUrl);

  // DOM get_file URL arrives first, then the observed final URL.
  ctx = makeCandidates();
  ctx.addCandidate(originUrl, 'Page', 'video/mp4', null, originUrl);
  ctx.addCandidate(finalUrl, 'Page', 'video/mp4', null, originUrl);
  assert.equal(ctx.candidates.size, 1, 'one entry per video');
  assert.deepEqual([...ctx.candidates.keys()], [originUrl]);
  assert.equal(ctx.candidates.get(originUrl).finalUrl, finalUrl);
});

test('active-file capture list keeps qualities, dedupes, ignores unrelated media and clears on navigation', async () => {
  const env = makeEnv();
  await env.tick();
  const list = async () => (await env.fireMessage({ type: 'captureList', tabId: 7 })).items;

  assert.equal((await list()).length, 0, 'nothing captured before an active file is reported');

  // The video starts at 480p: that stream is the only capture-list entry.
  await env.fireMessage(
    { type: 'activeMedia', url: 'https://cdn.test/movie/480p/index.m3u8', elementKey: 'v1' },
    { tab: { id: 7 } });
  env.observeGet({ url: 'https://cdn.test/movie/480p/index.m3u8' });
  await env.tick(40);
  let items = await list();
  assert.deepEqual(Array.from(items, (i) => i.quality), ['480p'], JSON.stringify(items));

  // Switching quality adds the 720p stream and keeps the captured 480p.
  await env.fireMessage(
    { type: 'activeMedia', url: 'https://cdn.test/movie/720p/index.m3u8', elementKey: 'v1' },
    { tab: { id: 7 } });
  env.observeGet({ url: 'https://cdn.test/movie/720p/index.m3u8' });
  await env.tick(40);
  items = await list();
  assert.deepEqual(Array.from(items, (i) => i.quality), ['480p', '720p'], JSON.stringify(items));

  // Re-observing the same stream is deduped by URL + quality.
  env.observeGet({ url: 'https://cdn.test/movie/480p/index.m3u8' });
  await env.tick(40);
  assert.equal((await list()).length, 2, 'no duplicate entry for the same stream');

  // Unrelated background/ad media is not captured nor forwarded.
  env.observeGet({ url: 'https://ads.test/preroll/ad.mp4' });
  await env.tick(40);
  assert.equal((await list()).length, 2, 'ad media is ignored');
  assert.equal(env.state.tabMessages.filter((m) => m.msg && /ad\.mp4/.test(m.msg.url)).length, 0,
    'unrelated media is not handed to content.js');

  // Navigation (SPA URL change or a real load) clears the list.
  env.chrome.tabs.onUpdated.fire(7, { status: 'loading' });
  assert.equal((await list()).length, 0, 'navigation clears the capture list');
});

test('same CDN directory keeps different files apart on one element', async () => {
  // File-host style: every video comes from one /storage/media directory, so
  // a file switch on the same <video> element must reset the list instead of
  // merging two unrelated files.
  const env = makeEnv();
  await env.tick();
  const list = async () => (await env.fireMessage({ type: 'captureList', tabId: 9 })).items;
  await env.fireMessage(
    { type: 'activeMedia', url: 'https://cdn.test/storage/media/IMG_3188.mp4?token=1', elementKey: 'v1' },
    { tab: { id: 9 } });
  let items = await list();
  assert.deepEqual(Array.from(items, (i) => i.filename), ['IMG_3188.mp4']);
  await env.fireMessage(
    { type: 'activeMedia', url: 'https://cdn.test/storage/media/IMG_3250.mp4?token=2', elementKey: 'v1' },
    { tab: { id: 9 } });
  items = await list();
  assert.deepEqual(Array.from(items, (i) => i.filename), ['IMG_3250.mp4'],
    'a different file in the same directory starts a fresh capture list');
});

test('a re-signed address replaces the stale same-quality capture', async () => {
  const env = makeEnv();
  await env.tick();
  const list = async () => (await env.fireMessage({ type: 'captureList', tabId: 11 })).items;
  await env.fireMessage(
    { type: 'activeMedia', url: 'https://cdn.test/storage/media/movie.mp4?token=old', elementKey: 'v1' },
    { tab: { id: 11 } });
  await env.fireMessage(
    { type: 'activeMedia', url: 'https://cdn.test/storage/media/movie.mp4?token=new', elementKey: 'v1' },
    { tab: { id: 11 } });
  const items = await list();
  assert.equal(items.length, 1, JSON.stringify(items));
  assert.match(items[0].url, /token=new/, 'the fresh signed address wins');
});

test('capture-list eviction keeps seen keys for other qualities of the same URL', () => {
  const env = makeEnv();
  const list = { entries: [], seen: new Set() };
  // The 480p entry is evicted first while the 720p entry of the SAME URL
  // survives at the end of the list: its dedupe key must survive too.
  list.entries.push({ url: 'https://cdn.test/a.m3u8', quality: '480p' });
  for (let i = 0; i < 45; i++) list.entries.push({ url: `https://cdn.test/v${i}.m3u8`, quality: '' });
  list.entries.push({ url: 'https://cdn.test/a.m3u8', quality: '720p' });
  list.seen = new Set(list.entries.map((entry) => entry.url + '|' + entry.quality));
  env.context.evictCaptureEntries(list);
  assert.equal(list.entries.length, 40);
  assert.equal(list.seen.has('https://cdn.test/a.m3u8|480p'), false, 'evicted key is gone');
  assert.equal(list.seen.has('https://cdn.test/a.m3u8|720p'), true,
    'a surviving entry keeps its key even when another quality of the URL was evicted');
});

test('mediaDetected carries the observed size and Content-Disposition filename', async () => {
  const env = makeEnv();
  await env.tick();
  const sent = [];
  env.chrome.tabs.sendMessage = async (tabId, msg) => { sent.push({ tabId, msg }); };
  const url = 'https://cdn.site.test/video/4687.mp4';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Length', value: '5242880' },
      { name: 'Content-Disposition',
        value: "attachment; filename*=UTF-8''caf%C3%A9%20clip.mp4" }
    ]
  });
  await env.tick(60);
  const detected = sent.filter((s) => s.msg && s.msg.type === 'mediaDetected');
  assert.equal(detected.length, 1, 'the observed media response is forwarded once');
  const msg = detected[0].msg;
  assert.equal(msg.size, 5242880, 'observed Content-Length is forwarded, not discarded');
  assert.equal(msg.sizeKind, 'EXACT');
  assert.equal(msg.filename, 'café clip.mp4', 'RFC 5987 filename* is decoded');
});

test('probeSizes forwards observed per-URL headers and cookies to the host probe', async () => {
  const env = makeEnv();
  await env.tick();
  const observedUrl = 'https://cdn.site.test/private/4687.mp4';
  env.observeGet({
    url: observedUrl,
    headers: [{ name: 'Content-Type', value: 'video/mp4' }],
    requestHeaders: [
      { name: 'User-Agent', value: 'Browser/1' },
      { name: 'Referer', value: 'https://site.test/watch/4687' },
      { name: 'Cookie', value: 'session=abc' },
      { name: 'Range', value: 'bytes=100-' }
    ]
  });
  const plainUrl = 'https://cdn.site.test/other.mp4';
  const resp = await env.fireMessage({
    type: 'probeSizes', urls: [observedUrl, plainUrl], pageUrl: 'https://site.test/watch/4687'
  });
  assert.equal(resp.ok, true);
  const probe = env.state.nativeRequests.filter((m) => m.action === 'probe').pop();
  assert.ok(probe.evidence, 'evidence map is attached');
  const ev = probe.evidence[observedUrl];
  assert.ok(ev, 'observed URL has evidence');
  assert.equal(ev.headers['User-Agent'], 'Browser/1');
  assert.equal(ev.headers.Referer, 'https://site.test/watch/4687');
  assert.equal(ev.headers.Range, undefined, 'captured partial Range is never replayed');
  assert.equal(ev.cookies, 'session=abc');
  assert.equal(probe.evidence[plainUrl], undefined, 'unobserved URLs stay anonymous');
});

test('desktop classification policy configures the worker and mirrors to content storage', async () => {
  const env = makeEnv();
  await env.tick();
  await env.context.savePolicy({
    media_exts: ['mp4', 'ts'], segment_exts: ['m4s'], url_patterns: ['stream/\\d+']
  });
  assert.equal(vm.runInContext("viableMedia('https://x.test/clip.ts', '')", env.context), true,
    'configured media extension is accepted');
  assert.equal(vm.runInContext("viableMedia('https://x.test/seg.m4s', 'video/mp4')", env.context), false,
    'configured segment list still excludes fragments');
  assert.equal(vm.runInContext("viableMedia('https://x.test/stream/42', '')", env.context), true,
    'configured URL pattern is honoured');
  assert.equal(vm.runInContext("viableMedia('https://x.test/playlist/123', '')", env.context), false,
    'default URL pattern is replaced by the desktop list');
  const mirror = env.stored.classifyConfig;
  assert.ok(mirror, 'content scripts receive the classifier mirror');
  assert.deepEqual(Array.from(mirror.media_exts), ['mp4', 'ts']);
  assert.deepEqual(Array.from(mirror.segment_exts), ['m4s']);
  assert.deepEqual(Array.from(mirror.manifest_exts), ['m3u8', 'mpd'], 'empty lists keep defaults');
});

test('showFileInfo reuses one deterministic captureId and shares overlapping duplicates', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://site.test/get_file/0/token/4687.mp4';
  const message = { type: 'showFileInfo', url, title: 'Some Title' };
  const sender = { tab: { id: 7, title: 'Some Title', url: 'https://site.test/watch/4687' } };
  await env.fireMessage(message, sender);
  await env.fireMessage(message, sender);
  let fis = env.state.nativeRequests.filter((m) => m.action === 'fileInfo');
  assert.equal(fis.length, 2);
  assert.match(fis[0].captureId, /^mydm-fi-[0-9a-z]+$/);
  assert.equal(fis[0].captureId, fis[1].captureId,
    'same tab + durable URL always maps to the same captureId');
  // Another tab gets its own key; the URL alone is not the identity.
  await env.fireMessage(message, { tab: { id: 8, url: 'https://site.test/watch/4687' } });
  fis = env.state.nativeRequests.filter((m) => m.action === 'fileInfo');
  assert.notEqual(fis[2].captureId, fis[0].captureId);

  // Overlapping duplicate requests collapse to one native frame.
  const before = env.state.nativeRequests.filter((m) => m.action === 'fileInfo').length;
  const [a, b] = await Promise.all([
    env.fireMessage(message, sender),
    env.fireMessage(message, sender)
  ]);
  assert.equal(a.ok && b.ok, true);
  assert.equal(env.state.nativeRequests.filter((m) => m.action === 'fileInfo').length, before + 1,
    'one in-flight native fileInfo frame for the same captureId');
});

test('showFileInfo uses media tab title plus extension ahead of server filename', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://cdn.site.test/video/opaque';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: 'attachment; filename="Real Name.mp4"' }
    ]
  });
  await env.fireMessage({ type: 'showFileInfo', url, title: 'Page | Title' },
    { tab: { id: 7, title: 'Page | Title' } });
  const fi = env.state.nativeRequests.filter((m) => m.action === 'fileInfo')[0];
  assert.equal(fi.filename, 'Page - Title.mp4');
});

test('isOpaqueFilename mirrors the native opaque-stem rules', async () => {
  const env = makeEnv();
  await env.tick();
  const opaque = (name) => vm.runInContext(`isOpaqueFilename(${JSON.stringify(name)})`, env.context);
  for (const generic of ['remote_control.php', 'GET_FILE.MP4', 'download', 'index.m3u8', 'default.bin']) {
    assert.equal(opaque(generic), true, generic);
  }
  assert.equal(opaque('a'.repeat(32) + '.mp4'), true, '32-char hex stem');
  assert.equal(opaque('0123456789ABCDEF0123456789abcdef.mp4'), true, 'uppercase hex stem');
  assert.equal(opaque('a'.repeat(31) + '.mp4'), false, 'short hex stem is kept');
  assert.equal(opaque('clip_' + 'a'.repeat(59) + '.mp4'), true, '64-char token stem');
  assert.equal(opaque('clip_' + 'a'.repeat(58) + '.mp4'), false, '63-char token stem is kept');
  assert.equal(opaque('Human Video Name.mp4'), false);
  assert.equal(opaque(''), false);
});

test('pickCaptureFilename returns only trustworthy human names, otherwise empty', async () => {
  const env = makeEnv();
  await env.tick();
  const pick = (opts) => vm.runInContext(`pickCaptureFilename(${JSON.stringify(opts)})`, env.context);
  // Human explicit and Content-Disposition names are preserved verbatim.
  assert.equal(pick({ explicit: 'Real Name.mp4' }), 'Real Name.mp4');
  assert.equal(pick({ headers: { 'Content-Disposition': 'attachment; filename="Real Name.mp4"' } }),
    'Real Name.mp4');
  // Generic script endpoints and opaque server tokens are not human names.
  assert.equal(pick({ explicit: 'remote_control.php' }), '');
  assert.equal(pick({
    headers: { 'Content-Disposition': 'inline; filename="' + 'a'.repeat(32) + '.mp4"' }
  }), '');
  // URL basenames and title+guessed-extension synthesis were removed; the
  // native host resolves those from the tab title it already receives.
  assert.equal(pick({
    url: 'https://cdn.site.test/video/4687.mp4', title: 'Page Title', mime: 'video/mp4'
  }), '');
  assert.equal(pick({
    url: 'https://cdn.site.test/remote_control.php?file=4687.mp4', title: 'Page Title'
  }), '');
});

test('showFileInfo leaves an opaque Content-Disposition name to the native resolver', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://cdn.site.test/video/opaque';
  const opaque = 'a'.repeat(32) + '.mp4';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: `inline; filename="${opaque}"` }
    ]
  });
  await env.fireMessage({ type: 'showFileInfo', url, title: 'Human Page Title' },
    { tab: { id: 7, title: 'Human Page Title' } });
  const fi = env.state.nativeRequests.filter((m) => m.action === 'fileInfo')[0];
  assert.equal(fi.filename, 'Human Page Title.mp4',
    'opaque hex CD name is replaced by the human title plus the media extension');
  assert.equal(fi.tabTitle, 'Human Page Title', 'the human title is still sent');
});

test('showFileInfo ignores an empty filename* instead of using the charset token', async () => {
  // bunkr's CDN sends exactly this: no filename value, only the RFC 5987
  // charset marker. `UTF-8` must never become the capture name.
  const env = makeEnv();
  await env.tick();
  const url = 'https://cdn.site.test/video/4687.mp4';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: `attachment; filename=""; filename*=UTF-8''` }
    ]
  });
  await env.fireMessage({ type: 'showFileInfo', url, title: 'Human Page Title' },
    { tab: { id: 7, title: 'Human Page Title' } });
  const fi = env.state.nativeRequests.filter((m) => m.action === 'fileInfo')[0];
  assert.equal(fi.filename, 'Human Page Title.mp4',
    'empty filename* yields no server name; the media tab title is used, never `UTF-8`');
  assert.equal(fi.tabTitle, 'Human Page Title', 'the real tab title is still sent');
});

test('dispositionFilename parses filename* strictly and falls back to filename', async () => {
  const env = makeEnv();
  await env.tick();
  const parse = (v) => vm.runInContext(`dispositionFilename(${JSON.stringify(v)})`, env.context);
  const pick = (opts) => vm.runInContext(`pickCaptureFilename(${JSON.stringify(opts)})`, env.context);
  // Empty encoded value: absent, never the charset token.
  assert.equal(parse(`attachment; filename=""; filename*=UTF-8''`), '');
  assert.equal(pick({ headers: { 'Content-Disposition': `attachment; filename=""; filename*=UTF-8''` } }),
    '', 'the bogus charset token must not flow through pickCaptureFilename');
  // A later plain filename still wins when filename* is empty.
  assert.equal(parse(`attachment; filename="Real Name.mp4"; filename*=UTF-8''`), 'Real Name.mp4');
  // Well-formed filename* still wins.
  assert.equal(parse(`attachment; filename*=UTF-8''caf%C3%A9%20clip.mp4`), 'café clip.mp4');
  // Unknown charset: fall through to the plain parameter.
  assert.equal(parse(`attachment; filename*=unknown-charset''x.mp4; filename="Plain.mp4"`), 'Plain.mp4');
  // RFC 5987 latin-1 decodes byte-for-byte.
  assert.equal(parse(`attachment; filename*=iso-8859-1''r%E9sum%E9.mp4`), 'résumé.mp4');
});

test('showFileInfo uses the media tab title for generic explicit and title-only candidates', async () => {
  const env = makeEnv();
  await env.tick();
  await env.fireMessage({
    type: 'showFileInfo',
    url: 'https://cdn.site.test/remote_control.php?file=4687.mp4&token=abc',
    title: 'Human Page Title', filename: 'remote_control.php', mime: 'video/mp4'
  }, { tab: { id: 7, title: 'Human Page Title' } });
  await env.fireMessage({
    type: 'showFileInfo',
    url: 'https://cdn.site.test/get_file/0/token/4687',
    title: 'Human Page Title', mime: 'video/mp4'
  }, { tab: { id: 8, title: 'Human Page Title' } });
  const fis = env.state.nativeRequests.filter((m) => m.action === 'fileInfo');
  assert.equal(fis.length, 2);
  assert.equal(fis[0].filename, 'Human Page Title.mp4',
    'generic script-stem explicit name is replaced by the tab title');
  assert.equal(fis[1].filename, 'Human Page Title.mp4',
    'title-only media capture gets the tab title plus the media extension');
  assert.equal(fis[0].tabTitle, 'Human Page Title');
  assert.equal(fis[1].tabTitle, 'Human Page Title');
});

test('media filename title synthesis covers HLS and DASH and falls back for generic titles', async () => {
  const env = makeEnv();
  await env.tick();
  await env.fireMessage({
    type: 'showFileInfo',
    url: 'https://cdn.site.test/master.m3u8', mime: 'application/vnd.apple.mpegurl'
  }, { tab: { id: 7, title: 'My HLS Stream' } });
  await env.fireMessage({
    type: 'showFileInfo',
    url: 'https://cdn.site.test/manifest.mpd', mime: 'application/dash+xml'
  }, { tab: { id: 8, title: 'My DASH Movie' } });
  // Generic/missing title falls back to the existing server name rules.
  await env.fireMessage({
    type: 'showFileInfo',
    url: 'https://cdn.site.test/get_file/0/token/4687',
    title: 'Video', mime: 'video/mp4'
  }, { tab: { id: 9, title: 'Video' } });
  env.observeGet({
    url: 'https://cdn.site.test/video/opaque',
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: 'attachment; filename="Real Name.mp4"' }
    ]
  });
  await env.fireMessage({
    type: 'showFileInfo', url: 'https://cdn.site.test/video/opaque', title: 'www.site.test'
  }, { tab: { id: 10, title: 'www.site.test' } });
  const fis = env.state.nativeRequests.filter((m) => m.action === 'fileInfo');
  assert.equal(fis[0].filename, 'My HLS Stream.m3u8');
  assert.equal(fis[1].filename, 'My DASH Movie.mpd');
  assert.equal(fis[2].filename, '', 'generic title and no server name stay empty');
  assert.equal(fis[3].filename, 'Real Name.mp4',
    'domain-like generic title falls back to the existing server filename');
});

test('HLS/DASH body bridge names captures from the tab title and keeps source names in bulk', async () => {
  const env = makeEnv();
  await env.tick();
  env.observeGet({ url: 'https://site.test/master.m3u8' });
  await env.fireMessage(
    { type: 'hlsBody', tabId: 7, url: 'https://site.test/master.m3u8',
      body: '#EXTM3U\n#EXTINF:1,\nx.ts\n' },
    { tab: { id: 7, title: 'My HLS Stream', url: 'https://site.test/watch/1' } });
  await env.tick(120);
  const hls = env.state.nativeRequests.filter((m) => m.action === 'media');
  assert.equal(hls.length, 1);
  assert.equal(hls[0].filename, 'My HLS Stream.m3u8');

  const dashEnv = makeEnv();
  await dashEnv.tick();
  dashEnv.observeGet({ url: 'https://site.test/stream.php?id=1' });
  await dashEnv.fireMessage(
    { type: 'hlsBody', tabId: 7, url: 'https://site.test/stream.php?id=1',
      body: '<?xml version="1.0"?>\n<MPD></MPD>' },
    { tab: { id: 7, title: 'My DASH Movie', url: 'https://site.test/watch/2' } });
  await dashEnv.tick(120);
  const dash = dashEnv.state.nativeRequests.filter((m) => m.action === 'media');
  assert.equal(dash.length, 1);
  assert.equal(dash[0].filename, 'My DASH Movie.mpd');

  // "Add all detected media" keeps the source names rather than deriving a
  // filename from the page title.
  const bulk = await env.context.bulkEnqueue(
    [{ url: 'https://site.test/clip.mp4', filename: 'source-name.mp4' }],
    'https://site.test/watch/1', 'My HLS Stream');
  assert.equal(bulk.count, 1);
  const bulkDto = env.state.nativeRequests.filter((m) => m.action === 'enqueue').pop();
  assert.ok(bulkDto);
  assert.equal(bulkDto.filename, 'source-name.mp4');
});

test('fullPageUrl prefers a full page address over origin-only referrers', async () => {
  const env = makeEnv();
  await env.tick();
  const full = (...args) => vm.runInContext(
    `fullPageUrl(${args.map((a) => JSON.stringify(a)).join(', ')})`, env.context);
  assert.equal(full('https://site.test/', 'https://site.test/watch/4687?episode=2'),
    'https://site.test/watch/4687?episode=2');
  assert.equal(full('https://site.test/watch/1', 'https://other.test/frame'),
    'https://site.test/watch/1');
  assert.equal(full('https://site.test/'), 'https://site.test/');
  assert.equal(full('', 'about:blank'), '');
});

test('showFileInfo saves the full tab address for a video in an embedded player', async () => {
  const env = makeEnv();
  await env.tick();
  const url = 'https://cdn.site.test/remote_control.php?file=4687.mp4&token=abc';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: 'attachment; filename="Server.mp4"' }
    ]
  });
  await env.fireMessage({
    type: 'showFileInfo', url, title: 'Embedded Player',
    pageUrl: 'https://site.test/embed/player?id=4687', mime: 'video/mp4'
  }, {
    tab: { id: 7, title: 'My Embedded Video',
           url: 'https://site.test/watch/4687?episode=2#player' }
  });
  const fi = env.state.nativeRequests.filter((m) => m.action === 'fileInfo')[0];
  assert.ok(fi);
  assert.equal(fi.source_url, 'https://site.test/watch/4687?episode=2#player',
    'the full top-level tab address wins over the embedded-frame pageUrl');
  assert.equal(fi.filename, 'My Embedded Video.mp4');
  assert.equal(fi.tabTitle, 'My Embedded Video');
});

test('popup download carries tab title and full tab address for media naming', async () => {
  const env = makeEnv();
  await env.tick();
  env.chrome.tabs.get = async (id) => ({
    id, url: 'https://site.test/watch/4687?episode=2', title: 'Popup Tab Title'
  });
  const url = 'https://cdn.site.test/remote_control.php?file=4687.mp4&token=abc';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: 'attachment; filename="Server.mp4"' }
    ]
  });
  const result = await env.fireMessage({
    type: 'download', url, filename: '', title: 'captured stream',
    tabTitle: 'Popup Tab Title', tabId: 7,
    pageUrl: 'https://site.test/watch/4687?episode=2'
  }, {});
  assert.equal(result.ok, true);
  const dto = enqueues(env)[0];
  assert.ok(dto);
  assert.equal(dto.filename, 'Popup Tab Title.mp4');
  assert.equal(dto.sourceUrl, 'https://site.test/watch/4687?episode=2');
  assert.equal(dto.tabUrl, 'https://site.test/watch/4687?episode=2');
});

test('right-click link download keeps the existing name logic, not the tab title', async () => {
  const env = makeEnv();
  await env.tick();
  env.chrome.tabs.get = async (id) => ({
    id, url: 'https://site.test/watch/4687', title: 'Human Tab Title'
  });
  const url = 'https://cdn.site.test/remote_control.php?file=4687.mp4&token=abc';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: 'attachment; filename="Server Name.mp4"' }
    ]
  });
  env.chrome.contextMenus.onClicked.fire({
    menuItemId: 'mydm-download', linkUrl: url
  }, {
    id: 7, url: 'https://site.test/watch/4687', title: 'Human Tab Title'
  });
  await env.tick(100);
  const dto = enqueues(env)[0];
  assert.ok(dto, 'right-click download must enqueue');
  assert.equal(dto.tabTitle, 'Human Tab Title');
  assert.equal(dto.filename, 'Server Name.mp4',
    'right-click link download keeps the server/source name, not the tab title');
});

test('media title naming skips quality labels and supports FLAC/TS extensions', async () => {
  const env = makeEnv();
  await env.tick();
  env.observeGet({
    url: 'https://cdn.site.test/download?file=track.flac',
    headers: [
      { name: 'Content-Type', value: 'audio/flac' },
      { name: 'Content-Disposition', value: 'attachment; filename="Server Track.flac"' }
    ]
  });
  await env.fireMessage({
    type: 'showFileInfo', url: 'https://cdn.site.test/download?file=track.flac',
    title: '1080p', mime: 'audio/flac'
  }, { tab: { id: 7, title: '1080p' } });
  await env.fireMessage({
    type: 'showFileInfo', url: 'https://cdn.site.test/stream.ts',
    title: '(1) My Recording', mime: 'video/mp2t'
  }, { tab: { id: 8, title: '(1) My Recording' } });
  const fis = env.state.nativeRequests.filter((m) => m.action === 'fileInfo');
  assert.equal(fis[0].filename, 'Server Track.flac',
    'quality label title falls back to the server filename');
  assert.equal(fis[1].filename, 'My Recording.ts',
    'leading numbering is stripped and TS keeps its extension');
});

test('browser download saves the full tab address and keeps browser naming', async () => {
  const env = makeEnv();
  await env.tick();
  env.chrome.tabs.get = async (id) => ({
    id, url: 'https://site.test/watch/4687?episode=2#player',
    title: 'Human Tab Title'
  });
  const url = 'https://cdn.site.test/video/4687.mp4';
  env.web.onSendHeaders.fire({
    requestId: 'fix5', url, method: 'GET', type: 'media', tabId: 7, frameId: 0,
    initiator: 'https://origin.site.test', documentUrl: 'https://site.test/frame',
    requestHeaders: [{ name: 'Referer', value: 'https://site.test/frame' }]
  });
  env.web.onHeadersReceived.fire({
    requestId: 'fix5', url, method: 'GET', type: 'media', tabId: 7, frameId: 0,
    statusCode: 200, responseHeaders: [
      { name: 'Content-Type', value: 'video/mp4' },
      { name: 'Content-Disposition', value: 'attachment; filename="Server Name.mp4"' }
    ]
  });
  env.fireDownload({
    url, finalUrl: url, filename: 'Server Name.mp4',
    referrer: 'https://referrer.site.test/page', mime: 'video/mp4'
  });
  await env.tick(100);
  const dto = enqueues(env)[0];
  assert.ok(dto);
  assert.equal(dto.sourceUrl, 'https://site.test/watch/4687?episode=2#player',
    'full tab address beats origin initiator and referrer');
  assert.equal(dto.filename, 'Server Name.mp4',
    'browser-download takeover keeps its existing server/browser name');
});

test('bulk title-only candidate sends empty filename to the native resolver', async () => {
  const env = makeEnv();
  await env.tick();
  const result = await env.context.bulkEnqueue(
    [{ url: 'https://site.test/remote_control.php?token=abc', filename: '', title: 'Item Title' }],
    'https://site.test/watch/1', 'Human Page Title');
  assert.equal(result.count, 1);
  const dto = enqueues(env)[0];
  assert.ok(dto);
  assert.equal(dto.filename, '');
  assert.equal(dto.tabTitle, 'Human Page Title');
});

test('a media URL answered with an HTML/JSON error body is never taken over or sized', async () => {
  // Expired signed link / login stub: 200 OK, text/html, tiny Content-Length.
  const env = makeEnv();
  await env.tick();
  const sent = [];
  env.chrome.tabs.sendMessage = async (tabId, msg) => { sent.push({ tabId, msg }); };
  const url = 'https://cdn.site.test/remote_control.php?file=4687.mp4&acctoken=expired';
  env.observeGet({
    url,
    headers: [
      { name: 'Content-Type', value: 'text/html; charset=utf-8' },
      { name: 'Content-Length', value: '37' }
    ]
  });
  // Passive detection must not forward it to the content script.
  await env.tick(40);
  assert.equal(sent.filter((s) => s.msg && s.msg.type === 'mediaDetected').length, 0,
    'an HTML error body at a media URL is not media');
  const watcher = vm.runInContext('RequestWatcher', env.context);
  assert.strictEqual(watcher.find(url).size, undefined,
    'the error page length must not be recorded as an exact size');
  // Automatic takeover also refuses it and leaves the browser download alone.
  env.fireDownload({
    url, finalUrl: url, filename: '4687.mp4', totalBytes: 37, fileSize: 37
  });
  await env.tick(120);
  assert.equal(enqueues(env).length, 0, 'no 37-byte copy is persisted');
  assert.equal(env.state.cancels.length, 0, 'the browser download is left alone');
  assert.equal((env.stored.recentSkips || []).slice(-1)[0].reason, 'HTTP_ERROR');
});

test('a document-type probe result is dropped by the classifier/host contract', () => {
  const classify = require(path.join(EXT, 'classify.js'));
  classify.reset();
  assert.equal(classify.isViableMedia('https://cdn.site.test/a.mp4', 'application/json'), false);
  const bg = fs.readFileSync(path.join(EXT, 'background.js'), 'utf8');
  assert.match(bg, /MyDMClassify\.isDocumentMime\(contentType\)/,
    'sizeFromHeaders rejects document-type Content-Length on media URLs');
  assert.match(bg, /MyDMClassify\.isDocumentMime\(observedType\)/,
    'automatic takeover skips soft-error documents');
  const main = fs.readFileSync(path.join(__dirname, '..', 'native', 'main.cpp'), 'utf8');
  assert.match(main, /bool probe_document_type\(const std::string& content_type\)/);
  assert.match(main, /if \(probe_document_type\(content_type\)\) return 0;/);
  assert.match(main, /if \(probe_document_type\(get\("content-type"\)\)\) return 0;/);
});
