// Exercise the actual extension worker with a disposable Chromium Port shim.
// No browser registration, HTTP transport or installed host is involved.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {spawn} = require('node:child_process');
const {once} = require('node:events');

const host = spawn(process.argv[2], ['--native-host'], {stdio: ['pipe', 'pipe', 'inherit']});
const exited = once(host, 'exit');
let receive, disconnect, onMessage, capture;
let frames = Buffer.alloc(0);
let fallbacks = 0;
const noopEvent = {addListener() {}};
const port = {
  onMessage: {addListener(fn) {receive = fn;}},
  onDisconnect: {addListener(fn) {disconnect = fn;}},
  postMessage(message) {
    if (message.action === 'enqueue') capture = message;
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
    receive(JSON.parse(frames.subarray(4, size + 4).toString()));
    frames = frames.subarray(size + 4);
  }
});
host.on('exit', () => disconnect?.());
let synced;
const ready = new Promise(resolve => {synced = resolve;});
const context = vm.createContext({
  URL, setTimeout, clearTimeout, console, importScripts() {}, RequestWatcher: {start() {}},
  fetch() {fallbacks++; throw new Error('HTTP fallback prohibited in this fixture');},
  chrome: {
    runtime: {
      onMessage: {addListener(fn) {onMessage = fn;}},
      onStartup: noopEvent, onInstalled: noopEvent,
      getManifest: () => ({version: '1.0'}),
      connectNative(name) {assert.equal(name, 'com.mydm.host'); return port;},
    },
    storage: {onChanged: noopEvent, local: {
      get: async defaults => defaults,
      set: async data => synced(data.capturePolicy),
    }},
    downloads: {onCreated: noopEvent, onDeterminingFilename: noopEvent},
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
  assert.equal(capture.manual, true);
  assert.ok(capture.captureId);
  const duplicate = await context.postToApp('enqueue', capture);
  assert.equal(duplicate.taskId, result.taskId);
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
