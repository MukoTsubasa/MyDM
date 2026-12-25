/* Phase 6 runtime tests for extension/content.js and firefox_extension/content.js.
 * Each candidate moves checking -> ready | unavailable; the floating button
 * appears only when ready, labels update as metadata arrives, a finished probe
 * with an unknown (zero) size is ready, and failed probes retry a bounded
 * number of times before becoming unavailable.
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');

function createElement(tag, id) {
  const el = {
    tagName: String(tag || 'div').toUpperCase(), id: id || '', className: '', children: [],
    parentElement: null, listeners: {}, style: {}, _attrs: {}, isConnected: true,
    _text: '', offsetWidth: 170, offsetHeight: 20,
    left: 100, top: 80, right: 740, bottom: 440, width: 640, height: 360,
    paused: false, ended: false, readyState: 0, currentSrc: '', src: '',
    setAttribute(name, value) { this._attrs[name] = String(value); },
    getAttribute(name) { return this._attrs[name]; },
    hasAttribute(name) { return name in this._attrs; },
    appendChild(child) { child.parentElement = this; this.children.push(child); return child; },
    remove() {
      this.isConnected = false;
      const parent = this.parentElement;
      if (parent) {
        const i = parent.children.indexOf(this);
        if (i >= 0) parent.children.splice(i, 1);
      }
    },
    addEventListener(type, fn) {
      (this.listeners[type] = this.listeners[type] || []).push(fn);
    },
    fire(type, event) {
      for (const fn of (this.listeners[type] || [])) {
        fn(Object.assign({
          stopPropagation() {}, preventDefault() {}, target: this,
          composedPath() { return [this]; }
        }, event || {}));
      }
    },
    get textContent() { return this._text; },
    set textContent(value) { this._text = String(value); this.children = []; },
    set innerHTML(html) {
      this.children = [];
      this._html = html;
      const re = /class="([^"]+)"/g;
      let match;
      while ((match = re.exec(html))) {
        const child = createElement(match[1].includes('mini') ? 'button' : 'span');
        child.className = match[1];
        this.appendChild(child);
      }
    },
    get innerHTML() { return this._html || ''; },
    closest() { return null; },
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
    querySelectorAll(selector) {
      const out = [];
      const parts = selector.split(',').map((s) => s.trim());
      const matches = (node, part) => part.startsWith('#')
        ? node.id === part.slice(1)
        : part.startsWith('.') ? node.className.split(' ').includes(part.slice(1))
          : node.tagName.toLowerCase() === part.toLowerCase();
      const walk = (node) => {
        for (const child of node.children) {
          if (parts.some((part) => matches(child, part))) out.push(child);
          walk(child);
        }
      };
      walk(this);
      return out;
    },
    getBoundingClientRect() {
      const bar = this.className && this.className.includes('mydm-vbtn');
      return bar
        ? { left: this.left, top: this.top, right: this.right, bottom: this.bottom, width: 170, height: 20 }
        : { left: this.left, top: this.top, right: this.right, bottom: this.bottom, width: this.width, height: this.height };
    },
    attachShadow() {
      const root = createElement('#shadow');
      root.parentNode = this;
      this.shadowRoot = root;
      return root;
    }
  };
  return el;
}

class FakeXHR {
  open() {}
  send() {}
  addEventListener() {}
  getResponseHeader() { return ''; }
}

function boot(kind, videoUrl) {
  const body = createElement('body');
  const head = createElement('head');
  const root = createElement('html');
  const video = createElement('video');
  video.paused = false;
  video.readyState = 2;
  video.currentSrc = videoUrl || '';
  video.src = videoUrl || '';
  const mediaList = videoUrl ? [video] : [];
  const findById = (node, id) => {
    if (!node) return null;
    if (node.id === id) return node;
    for (const child of (node.children || [])) {
      const hit = findById(child, id);
      if (hit) return hit;
    }
    return null;
  };
  const document = {
    readyState: 'complete', title: 'Test Page', body, head, documentElement: root,
    querySelector(selector) {
      if (selector === '.mydm-tip' || selector === '.mydm-dd') return null;
      if (selector === 'video' && mediaList.length) return video;
      return null;
    },
    querySelectorAll(selector) {
      if (String(selector).includes('video') && mediaList.length) return mediaList.slice();
      return [];
    },
    createElement(tag) { return createElement(tag); },
    getElementById(id) { return findById(body, id) || findById(head, id); },
    addEventListener() {},
    contains(el) { return !!(el && el.isConnected); }
  };
  body.parentElement = root;
  root.children.push(body);
  root.appendChild(head);
  const sent = [];
  const requests = [];
  let messageHandler = null;
  const history = { pushState() {}, replaceState() {} };
  const ctx = {
    console, URL, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {},
    location: { href: 'https://site.test/watch/1' },
    document, history,
    navigator: { userAgent: 'test' },
    MutationObserver: class { observe() {} },
    fetch: async () => ({ ok: true, headers: { get: () => 'video/mp4' } }),
    XMLHttpRequest: FakeXHR,
    innerWidth: 1280, innerHeight: 720,
    addEventListener() {}, removeEventListener() {},
    queueMicrotask,
    chrome: {
      runtime: {
        sendMessage(msg, cb) {
          sent.push(msg);
          const deferred = msg && (msg.type === 'probeSizes' || msg.type === 'streamSizes');
          if (deferred) {
            requests.push({ message: msg, cb });
            return;
          }
          if (cb) setTimeout(() => cb({ ok: true }), 2);
        },
        onMessage: { addListener(fn) { messageHandler = fn; } }
      },
      storage: {
        local: { get(defaults, cb) { cb({ detectMedia: true, classifyConfig: null }); } },
        onChanged: { addListener() {} }
      }
    }
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  if (kind === 'chrome') {
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'extension', 'classify.js'), 'utf8'), ctx,
      { filename: 'classify.js' });
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'extension', 'content.js'), 'utf8'), ctx,
      { filename: 'content.js' });
  } else {
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'firefox_extension', 'content.js'), 'utf8'), ctx,
      { filename: 'firefox-content.js' });
  }
  const buttons = () => kind === 'chrome'
    ? (() => {
      const host = body.children.find((child) => child.id === 'mydm-ui-host');
      return host && host.shadowRoot ? host.shadowRoot.querySelectorAll('.mydm-vbtn') : [];
    })()
    : body.children.filter((child) => child.className && child.className.includes('mydm-vbtn'));
  return { ctx, sent, requests, buttons, fireMessage: (msg) => messageHandler(msg) };
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function waitFor(predicate, timeout = 4000, message = 'condition') {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = predicate();
    if (value) return value;
    await wait(25);
  }
  assert.fail(message + ' not reached');
}

for (const kind of ['chrome', 'firefox']) {
  const label = kind === 'chrome' ? 'extension' : 'firefox_extension';

  test(`${label}: button is hidden while checking and a finished probe with unknown size is ready`, async () => {
    const url = 'https://cdn.test/clip.mp4';
    const env = boot(kind, url);
    await wait(180);
    assert.equal(env.buttons().length, 0, 'button must not show while checking');
    const probe = await waitFor(() => env.requests.find((r) => r.message.type === 'probeSizes'),
      2500, 'probeSizes request');
    assert.deepEqual(Array.from(probe.message.urls), [url]);
    probe.cb({ ok: true, sizes: { [url]: 0 } });
    const button = await waitFor(() => env.buttons()[0], 1000, 'ready button');
    assert.equal(button.style.display, 'flex');
    const text = button.querySelector('.mydm-label').textContent;
    assert.match(text, /^Download MP4/i, 'label uses the media type');
    assert.doesNotMatch(text, /0 B|unknown/i, 'unknown size is omitted rather than shown as zero');
  });

  test(`${label}: failed probes retry a bounded number of times then hide the button`, async () => {
    const env = boot(kind, 'https://cdn.test/bad.mp4');
    const first = await waitFor(() => env.requests.find((r) => r.message.type === 'probeSizes'),
      2500, 'first probe');
    first.cb({ ok: false });
    await waitFor(() => env.requests.filter((r) => r.message.type === 'probeSizes').length >= 2,
      1500, 'second probe');
    env.requests.filter((r) => r.message.type === 'probeSizes')[1].cb({ ok: true, sizes: {} });
    await waitFor(() => env.requests.filter((r) => r.message.type === 'probeSizes').length >= 3,
      2000, 'third probe');
    env.requests.filter((r) => r.message.type === 'probeSizes')[2].cb(null);
    await wait(700);
    assert.equal(env.requests.filter((r) => r.message.type === 'probeSizes').length, 3,
      'failed probes stop after the bounded retry count');
    assert.equal(env.buttons().length, 0, 'unavailable candidate has no button');
  });
}

test('extension: label updates as quality and size metadata arrive', async () => {
  const manifest = 'https://cdn.test/master.m3u8';
  const direct = 'https://cdn.test/file.mp4';
  const env = boot('chrome');
  env.fireMessage({ type: 'mediaDetected', url: manifest,
    contentType: 'application/vnd.apple.mpegurl' });
  env.fireMessage({ type: 'mediaDetected', url: direct, contentType: 'video/mp4' });
  const stream = await waitFor(() => env.requests.find((r) => r.message.type === 'streamSizes'),
    2500, 'streamSizes request');
  stream.cb({ ok: true, items: [
    { url: direct, label: '1080p', kind: 'MP4', size: 5242880 }
  ] });
  const button = await waitFor(() => env.buttons()[0], 1000, 'ready button');
  const text = button.querySelector('.mydm-label').textContent;
  assert.match(text, /1080p/);
  assert.match(text, /5\.00 MB/);
  assert.match(text, /MP4/);
});

test('firefox_extension: label updates as quality and size metadata arrive', async () => {
  const env = boot('firefox', 'https://cdn.test/master.m3u8');
  const stream = await waitFor(() => env.requests.find((r) => r.message.type === 'streamSizes'),
    2500, 'streamSizes request');
  stream.cb({ ok: true, items: [
    { url: 'https://cdn.test/v.mp4', label: '720p', kind: 'MP4', size: 5242880 }
  ] });
  const button = await waitFor(() => env.buttons()[0], 1000, 'ready button');
  const text = button.querySelector('.mydm-label').textContent;
  assert.match(text, /720p/);
  assert.match(text, /5\.00 MB/);
});

test('firefox_extension: observed mediaDetected is ready immediately', async () => {
  const env = boot('firefox');
  env.fireMessage({ type: 'mediaDetected', url: 'https://cdn.test/observed.mp4',
    contentType: 'video/mp4' });
  const button = await waitFor(() => env.buttons()[0], 500, 'observed media button');
  assert.equal(button.style.display, 'flex');
});
