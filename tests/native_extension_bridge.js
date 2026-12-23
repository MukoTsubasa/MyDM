// Exercise the actual extension worker with a disposable Chromium Port shim.
// No browser registration, HTTP transport or installed host is involved.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {spawn} = require('node:child_process');
const {once} = require('node:events');

const preview = process.argv[4] === 'preview';
const args = preview ? ['chrome-extension://nihibmlkjbinhokgdnchoennmdihbije/', '--parent-window=0'] :
                       ['--native-host'];
const host = spawn(process.argv[2], args, {stdio: ['pipe', 'pipe', 'inherit']});
const exited = once(host, 'exit');
let receive, disconnect, onMessage, capture;
const enqueueRequests = [];
const rawReplies = [];
let frames = Buffer.alloc(0);
let fallbacks = 0;
const noopEvent = {addListener() {}};
const port = {
  onMessage: {addListener(fn) {receive = fn;}},
  onDisconnect: {addListener(fn) {disconnect = fn;}},
  postMessage(message) {
    if (message.action === 'enqueue') {
      capture = message;
      enqueueRequests.push(message);
    }
    const payload = Buffer.from(JSON.stringify(message));
    const header = Buffer.alloc(4);
    header.writeUInt32LE(payload.length);
    host.stdin.write(Buffer.concat([header, payload]));
  },
};
host.stdout.on('data', data => {
  frames = Buffer.concat([frames, data]);
  while (frames.length >= 4) {
    const size = frames.readUInt32LE();
    assert.ok(size > 0 && size <= 1024 * 1024);
    if (frames.length < size + 4) return;
    const reply = JSON.parse(frames.subarray(4, size + 4).toString());
    rawReplies.push(reply);
    receive(reply);
    frames = frames.subarray(size + 4);
  }
});
host.on('exit', () => disconnect?.());
let synced;
const ready = new Promise(resolve => {synced = resolve;});
const stored = {};
const context = vm.createContext({
  URL, setTimeout, clearTimeout, console,
  importScripts(file) {
    if (file === 'classify.js') {
      vm.runInContext(fs.readFileSync(require('node:path').join(require('node:path').dirname(process.argv[3]), 'classify.js'), 'utf8'), context);
    }
  },
  RequestWatcher: {start() {}},
  fetch() {fallbacks++; throw new Error('HTTP fallback prohibited in this fixture');},
  chrome: {
    runtime: {
      onMessage: {addListener(fn) {onMessage = fn;}},
      onStartup: noopEvent, onInstalled: noopEvent,
      getManifest: () => preview ? JSON.parse(fs.readFileSync(
        require('node:path').join(require('node:path').dirname(process.argv[3]), 'manifest.json'),
        'utf8')) : {version: '1.0'},
      connectNative(name) {
        assert.equal(name, 'com.mydm.host');
        return port;
      },
    },
    storage: {onChanged: noopEvent, local: {
      get: async defaults => {
        const out = Object.assign({}, defaults || {});
        for (const key of Object.keys(out)) if (key in stored) out[key] = stored[key];
        return out;
      },
      set: async data => {
        Object.assign(stored, data || {});
        if (data && Object.prototype.hasOwnProperty.call(data, 'capturePolicy'))
          synced(data.capturePolicy);
      },
    }},
    downloads: {
      onCreated: noopEvent, onDeterminingFilename: noopEvent,
      ui: {setUiOptions: async () => {}},
      cancel: async () => {}, erase: async () => {}, search: async () => [],
    },
    extension: {isAllowedIncognitoAccess: async () => false},
    permissions: {request: async () => false},
    webNavigation: {getFrame: async () => null},
    tabs: {sendMessage: async () => {}, query: async () => [], create: async () => {}},
    contextMenus: {onClicked: noopEvent, create() {}},
    cookies: {getAll: async () => []},
  },
});

async function run() {
  vm.runInContext(fs.readFileSync(process.argv[3], 'utf8'), context);
  assert.equal((await ready).enabled, true);
  const result = await new Promise(resolve => onMessage({
    type: 'download', url: 'https://example.invalid/file.bin', filename: 'café.bin',
  }, {tab: {url: 'https://example.invalid/page'}}, resolve));
  assert.ok(result.ok, JSON.stringify(result));
  assert.equal(result.accepted_for_display, true);
  assert.equal(result.download_persisted, true);
  assert.equal(result.prompt_required, true);
  const firstRequest = enqueueRequests[0];
  assert.ok(firstRequest, 'enqueue request was sent');
  const firstReply = rawReplies.find(reply =>
    reply.id === firstRequest.id && reply.taskId !== undefined);
  assert.ok(firstReply, JSON.stringify(rawReplies));
  // The parsed reply must keep the echoed messaging id as `id`; the job id is
  // carried separately under `taskId` so exact pending-request binding works.
  assert.equal(firstReply.id, firstRequest.id);
  assert.notEqual(String(firstReply.id), String(firstReply.taskId));
  assert.equal(result.taskId, firstReply.taskId);
  assert.equal(capture.manual, true);
  assert.ok(capture.captureId);
  // The capture ring is written asynchronously; wait for the first entry.
  for (let i = 0; i < 100 && !(stored.recentCaptures || []).length; i++)
    await new Promise(resolve => setTimeout(resolve, 10));
  const recent = stored.recentCaptures;
  assert.equal(recent.length, 1, JSON.stringify(recent));
  assert.deepEqual(Object.keys(recent[0]).sort(),
                   ['filename', 'ok', 'time', 'url']);
  assert.equal(recent[0].ok, true);
  const status = await new Promise(resolve =>
    onMessage({type: 'status'}, {}, resolve));
  assert.equal(status.connected, true, JSON.stringify(status));
  assert.equal(status.transport, 'native');
  assert.ok(status.appVersion && status.appVersion.length > 0);
  assert.equal(typeof status.counts.queued, 'number');
  const duplicate = await context.postToApp('enqueue', capture);
  assert.equal(duplicate.taskId, result.taskId);
  assert.equal(duplicate.prompt_required, true);
  assert.equal(enqueueRequests.length, 2);
  const duplicateRequest = enqueueRequests[1];
  const duplicateReply = rawReplies.find(reply =>
    reply.id === duplicateRequest.id && reply.taskId !== undefined);
  assert.ok(duplicateReply, JSON.stringify(rawReplies));
  assert.equal(duplicateReply.id, duplicateRequest.id);
  assert.equal(duplicateReply.taskId, result.taskId);
  if (preview) {
    const failed = await context.postToApp('unsupported', {});
    assert.equal(failed.ok, false);
    // A dropped native host must not silently switch to HTTP.
    disconnect?.();
    const offline = await context.postToApp('ping', {});
    assert.equal(offline.ok, false);
  }
  assert.equal(fallbacks, 0);
  host.stdin.end();
  assert.equal((await exited)[0], 0);
  console.log(JSON.stringify({captureId: capture.captureId, filename: result.filename}));
}

const timeout = setTimeout(() => {host.kill(); process.exitCode = 1;}, 12000);
run().catch(error => {
  console.error(error);
  host.kill();
  process.exitCode = 1;
}).finally(() => clearTimeout(timeout));
