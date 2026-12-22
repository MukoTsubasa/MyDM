/* Runtime smoke test for extension/content.js in a minimal fake DOM.
 *
 * Verifies the pieces that page CSS/DOM cannot be trusted for in a headless
 * unit test: the overlay is built inside a shadow root, the floating bar is
 * positioned from its measured width, observed mediaDetected metadata (size,
 * Content-Disposition filename) reaches the tooltip and File Info payload,
 * duplicate clicks are single-flight, and SPA navigation clears the overlay.
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const EXT = path.join(__dirname, '..', 'extension');

function createElement(tag, id) {
  const el = {
    tagName: String(tag || 'div').toUpperCase(), id: id || '', className: '', children: [],
    parentElement: null, listeners: {}, style: {}, _attrs: {}, isConnected: true, _text: '',
    offsetWidth: 170, offsetHeight: 20,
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
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    fire(type, event) {
      for (const fn of (this.listeners[type] || [])) {
        fn(Object.assign({ stopPropagation() {}, preventDefault() {}, target: this }, event || {}));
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
        const child = createElement('span');
        child.className = match[1];
        if (match[1].includes('mini')) child.tagName = 'BUTTON';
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
      // A real floating bar's own measured width is its content width (about
      // 170px here), while the media element/body is 640x360 in this fixture.
      const width = this.className.includes('mydm-vbtn') ? 170 : this.width;
      const height = this.className.includes('mydm-vbtn') ? 20 : this.height;
      return { left: this.left, top: this.top, right: this.right, bottom: this.bottom,
               width, height };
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

class FakeXHR { open() {} send() {} addEventListener() {} }

function bootContent() {
  const body = createElement('body');
  const document = {
    readyState: 'complete', title: 'Test Page', body, documentElement: createElement('html'),
    querySelector() { return null; },
    querySelectorAll() { return []; },
    createElement(tag) { return createElement(tag); },
    getElementById() { return null; },
    addEventListener() {},
    contains(el) { return !!(el && el.isConnected); }
  };
  const sent = [];
  let messageHandler = null;
  const history = { pushState() {}, replaceState() {} };
  const ctx = {
    console, URL, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {},
    location: { href: 'https://site.test/watch/1' },
    document,
    history,
    navigator: { userAgent: 'test' },
    MutationObserver: class { observe() {} },
    fetch: async () => ({ ok: true, headers: { get: () => 'video/mp4' } }),
    XMLHttpRequest: FakeXHR,
    innerWidth: 1280, innerHeight: 720,
    addEventListener() {},
    chrome: {
      runtime: {
        sendMessage(msg, cb) { sent.push(msg); if (cb) setTimeout(() => cb({ ok: true }), 5); },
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
  vm.runInContext(fs.readFileSync(path.join(EXT, 'classify.js'), 'utf8'), ctx, { filename: 'classify.js' });
  vm.runInContext(fs.readFileSync(path.join(EXT, 'content.js'), 'utf8'), ctx, { filename: 'content.js' });
  return { ctx, sent, document, body, history, fireMessage: (msg) => messageHandler(msg) };
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('floating bar lives in a shadow root, shows observed metadata, is single-flight and clears on navigation', async () => {
  const env = bootContent();
  env.fireMessage({
    type: 'mediaDetected',
    url: 'https://cdn.site.test/remote_control.php?file=4687.mp4&token=abc',
    originUrl: 'https://site.test/get_file/0/token/4687.mp4/',
    contentType: 'video/mp4',
    size: 5242880,
    sizeKind: 'EXACT',
    filename: '4687.mp4'
  });
  await wait(180);

  const host = env.body.children.find((child) => child.id === 'mydm-ui-host');
  assert.ok(host, 'a fixed shadow host is appended to the page body');
  assert.equal(host.getAttribute('style').includes('position:fixed!important'), true);
  const root = host.shadowRoot;
  assert.ok(root, 'overlay uses a shadow root');
  const button = root.querySelector('.mydm-vbtn');
  assert.ok(button, 'floating button is created inside the shadow root');
  assert.equal(button.style.display, 'flex');
  // Measured-width positioning: right edge of the button matches the media
  // element right edge (640-wide element at x=100..740, button is 170 wide
  // -> left = 740 - 170 = 570), clamped into the 1280 viewport.
  assert.equal(button.style.left, '570px');
  assert.equal(button.style.top, '58px');
  assert.equal(env.body.children.filter((child) => child.className &&
    child.className.includes('mydm-vbtn')).length, 0, 'no overlay nodes leaked into body');

  // Hover tooltip shows the observed filename and observed size.
  button.fire('mouseenter');
  await wait(450);
  const tip = root.querySelector('.mydm-tip');
  assert.ok(tip, 'tooltip is created inside the shadow root');
  assert.match(tip.textContent, /4687\.mp4/);
  assert.match(tip.textContent, /5\.00 MB/);

  // Double click on the label: single-flight sends one File Info request
  // carrying the candidate filename and observed size.
  const label = button.querySelector('.mydm-label');
  label.fire('click');
  label.fire('click');
  await wait(30);
  let infos = env.sent.filter((msg) => msg.type === 'showFileInfo');
  assert.equal(infos.length, 1, 'overlapping clicks share one request');
  assert.equal(infos[0].url, 'https://site.test/get_file/0/token/4687.mp4/');
  assert.equal(infos[0].filename, '4687.mp4');
  assert.equal(infos[0].fileSize, 5242880);
  assert.equal(infos[0].sizeKind, 'EXACT');

  // After the reply a new click is allowed again; the worker/native
  // deterministic captureId is what dedupes repeated prompts.
  await wait(30);
  label.fire('click');
  await wait(30);
  infos = env.sent.filter((msg) => msg.type === 'showFileInfo');
  assert.equal(infos.length, 2);

  // SPA navigation clears the overlay and tooltip instead of leaving the old
  // file's bar over the new page.
  env.ctx.location.href = 'https://site.test/watch/2';
  env.history.pushState({}, '', '/watch/2');
  assert.equal(root.querySelector('.mydm-vbtn'), null, 'button removed on navigation');
  assert.equal(tip.style.display, 'none', 'tooltip hidden on navigation');
});
