/* MyDM MV3 service worker.
 *
 * Responsibilities:
 *  - correlate observed GET responses with browser downloads and hand them to
 *    the desktop app only when a durable acknowledgement is received
 *  - receive manual/context-menu/popup/bulk capture requests
 *  - passive media candidate detection and the opt-in HLS body bridge
 *  - native-first transport with idempotent HTTP fallback
 *
 * All listeners are registered synchronously at top level.  Any state that is
 * needed across worker restarts is stored in chrome.storage.local; everything
 * else is short-lived and bounded.
 */

importScripts('request-watcher.js');

RequestWatcher.start();

const HOST_NAME = 'com.mydm.host';
const DEFAULT_APP_URL = 'http://127.0.0.1:20260';
const EXT_VERSION = (function () {
  try { return chrome.runtime.getManifest().version || '0'; } catch (e) { return '0'; }
})();
const EXT_HEADER = 'chrome/' + EXT_VERSION;
const BASE_HEADERS = {
  'Content-Type': 'application/json',
  'X-MyDM-Extension': EXT_HEADER
};

const PATHS = {
  enqueue: '/enqueue',
  batch: '/batch',
  streamSizes: '/stream-sizes',
  probe: '/probe',
  fileInfo: '/file-info',
  sync: '/sync',
  ping: '/ping',
  media: '/media',
  status: '/ping'
};

const DEFAULT_POLICY = {
  enabled: true,
  allowed_extensions: [],
  blocked_sites: [],
  blocked_urls: [],
  appVersion: '',
  policyVersion: 0
};

let policy = Object.assign({}, DEFAULT_POLICY, { connected: false });
let policyLoaded = false;

/* ------------------------------------------------------------------ */
/* policy snapshot                                                     */
/* ------------------------------------------------------------------ */

async function loadPolicy() {
  if (policyLoaded) return policy;
  try {
    const stored = await chrome.storage.local.get({ capturePolicy: null });
    if (stored.capturePolicy && typeof stored.capturePolicy === 'object') {
      policy = Object.assign({}, DEFAULT_POLICY, stored.capturePolicy,
        { connected: false });
    }
  } catch (e) { /* ignore */ }
  policyLoaded = true;
  return policy;
}

async function savePolicy(data) {
  const clean = {
    enabled: data.enabled !== false,
    allowed_extensions: Array.isArray(data.allowed_extensions) ? data.allowed_extensions : [],
    blocked_sites: Array.isArray(data.blocked_sites) ? data.blocked_sites : [],
    blocked_urls: Array.isArray(data.blocked_urls) ? data.blocked_urls : [],
    appVersion: data.appVersion || data.app_version || '',
    policyVersion: data.policyVersion || data.policy_version || 0
  };
  policy = Object.assign({}, clean, { connected: true });
  policyLoaded = true;
  try {
    await chrome.storage.local.set({ capturePolicy: clean });
  } catch (e) { /* ignore */ }
  return policy;
}

function markDisconnected() {
  policy.connected = false;
}

async function getPolicy() {
  await loadPolicy();
  return policy;
}

function parseUrl(url) {
  try {
    const u = new URL(url);
    if (u.protocol === 'http:' || u.protocol === 'https:') return u;
  } catch (e) { /* ignore */ }
  return null;
}

function hostOf(site) {
  let s = String(site || '').trim().toLowerCase();
  s = s.replace(/^https?:\/\//, '').replace(/^\*\./, '');
  s = s.split('/')[0].split(':')[0];
  return s;
}

function isBlocked(url, pol) {
  const u = parseUrl(url);
  if (!u) return true;
  const host = u.hostname.toLowerCase();
  const sites = (pol && pol.blocked_sites) || [];
  for (const site of sites) {
    const s = hostOf(site);
    if (s && (host === s || host.endsWith('.' + s))) return true;
  }
  const urls = (pol && pol.blocked_urls) || [];
  for (const pattern of urls) {
    if (typeof pattern === 'string' && pattern && url.indexOf(pattern) !== -1) return true;
  }
  return false;
}

function extensionOf(value) {
  const path = String(value || '').split(/[?#]/)[0];
  const m = path.match(/\.([a-z0-9]{1,10})$/i);
  return m ? m[1].toLowerCase() : '';
}

function allowedByExtension(filename, url, allowed) {
  if (!Array.isArray(allowed) || !allowed.length) return true;
  const list = allowed.map((a) => String(a).toLowerCase().replace(/^\./, ''));
  const found = [extensionOf(filename), extensionOf(url)].filter(Boolean);
  return found.some((ext) => list.indexOf(ext) !== -1);
}

/* ------------------------------------------------------------------ */
/* native messaging                                                    */
/* ------------------------------------------------------------------ */

let nativePort = null;
let nativeEnabled = true;
let nativeDisabledUntil = 0;
let nativeBackoffMs = 0;
let nextNativeId = 1;
const pending = new Map();
const NATIVE_BACKOFF_BASE = 1000;
const NATIVE_BACKOFF_MAX = 30000;

function armNativeBackoff() {
  const base = nativeBackoffMs
    ? Math.min(nativeBackoffMs * 2, NATIVE_BACKOFF_MAX)
    : NATIVE_BACKOFF_BASE;
  nativeBackoffMs = base;
  const jitter = base * 0.2 * (Math.random() * 2 - 1); // +/-20%
  return Math.max(0, Math.round(base + jitter));
}

function resetNativeBackoff() {
  nativeBackoffMs = 0;
  nativeDisabledUntil = 0;
}

function connectNative() {
  const now = Date.now();
  if (!nativeEnabled || now < nativeDisabledUntil) return null;
  if (nativePort) return nativePort;
  try {
    nativePort = chrome.runtime.connectNative(HOST_NAME);
    nativePort.onMessage.addListener((msg) => {
      resetNativeBackoff();
      const id = msg && msg.id;
      const entry = pending.get(id);
      if (entry) {
        pending.delete(id);
        clearTimeout(entry.timer);
        entry.resolve(msg);
      }
    });
    nativePort.onDisconnect.addListener(() => {
      for (const entry of pending.values()) {
        clearTimeout(entry.timer);
        entry.resolve({ ok: false, error: 'native disconnected' });
      }
      pending.clear();
      nativePort = null;
      nativeDisabledUntil = Date.now() + armNativeBackoff();
      void chrome.runtime.lastError;
    });
    return nativePort;
  } catch (e) {
    nativeEnabled = false;
    nativeDisabledUntil = now + NATIVE_BACKOFF_MAX;
    return null;
  }
}

function nativeRequest(action, fields, timeoutMs) {
  const port = connectNative();
  if (!port) return Promise.resolve({ ok: false, error: 'native unavailable' });
  return new Promise((resolve) => {
    const id = nextNativeId++;
    const timer = setTimeout(() => {
      if (pending.has(id)) {
        pending.delete(id);
        resolve({ ok: false, error: 'native timeout' });
      }
    }, timeoutMs || 6000);
    pending.set(id, { resolve, timer });
    try {
      port.postMessage(Object.assign({}, fields, { id, action }));
    } catch (e) {
      clearTimeout(timer);
      pending.delete(id);
      resolve({ ok: false, error: String((e && e.message) || e) });
    }
  });
}

/* ------------------------------------------------------------------ */
/* HTTP fallback                                                       */
/* ------------------------------------------------------------------ */

async function httpRequest(path, options) {
  const opts = options || {};
  const method = opts.method || 'POST';
  const timeoutMs = opts.timeoutMs || 4000;
  let base = DEFAULT_APP_URL;
  try {
    const s = await chrome.storage.local.get({ appUrl: DEFAULT_APP_URL });
    base = (s.appUrl || DEFAULT_APP_URL).replace(/\/+$/, '');
  } catch (e) { /* ignore */ }
  const controller = (typeof AbortController !== 'undefined') ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : 0;
  try {
    const init = {
      method,
      headers: Object.assign({}, BASE_HEADERS),
      cache: 'no-store'
    };
    if (controller) init.signal = controller.signal;
    if (opts.body != null) init.body = JSON.stringify(opts.body);
    const response = await fetch(base + path, init);
    if (!response.ok) return { ok: false, error: 'HTTP ' + response.status };
    let json;
    try { json = await response.json(); } catch (e) { json = { ok: true }; }
    return (json && typeof json === 'object') ? json : { ok: true };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function httpSync() {
  let r = await httpRequest('/sync', { method: 'GET', timeoutMs: 3000 });
  if (r && r.ok !== false) return r;
  // Some app versions expose sync as a POST; try both, bounded.
  r = await httpRequest('/sync', { method: 'POST', body: {}, timeoutMs: 3000 });
  if (r && r.ok !== false) return r;
  return null;
}

/* ------------------------------------------------------------------ */
/* native-first transport with idempotent fallback                     */
/* ------------------------------------------------------------------ */

const inflight = new Set();
const inflightPromises = new Map();
let activeTransport = 'none';

/* Bounded ring of recent capture summaries for the popup.  Only url,
 * filename, ok and time are kept: never cookies, bodies or headers. */
const RECENT_CAP = 20;
let recentChain = Promise.resolve();

function recordCapture(entry) {
  const clean = {
    url: String((entry && entry.url) || '').slice(0, 2048),
    filename: String((entry && entry.filename) || '').slice(0, 200),
    ok: !!(entry && entry.ok),
    time: (entry && typeof entry.time === 'number' && isFinite(entry.time)) ? entry.time : Date.now()
  };
  recentChain = recentChain.then(async () => {
    try {
      const stored = await chrome.storage.local.get({ recentCaptures: [] });
      const list = Array.isArray(stored.recentCaptures) ? stored.recentCaptures.slice() : [];
      list.push(clean);
      while (list.length > RECENT_CAP) list.shift();
      await chrome.storage.local.set({ recentCaptures: list });
    } catch (e) { /* ignore */ }
  });
  return recentChain;
}

function recordCaptureResult(action, payload, result) {
  const ok = !!(result && result.ok);
  if (action === 'batch' && payload && Array.isArray(payload.items)) {
    const detailed = (result && Array.isArray(result.results)) ? result.results : [];
    payload.items.slice(0, RECENT_CAP).forEach((item, i) => {
      const r = detailed[i];
      recordCapture({
        url: (item && item.url) || '',
        filename: (r && r.filename) || (item && item.filename) || '',
        ok: r ? !!r.ok : ok
      });
    });
    return;
  }
  if (action === 'enqueue' || action === 'media') {
    if (!payload) return;
    recordCapture({
      url: payload.url || '',
      filename: (result && result.filename) || payload.filename || '',
      ok
    });
  }
}

function postToApp(action, payload) {
  const captureId = payload && payload.captureId;
  const key = captureId ? ('cap:' + captureId) :
    ('act:' + action + ':' + ((payload && payload.url) || ''));
  if (inflight.has(key)) {
    return inflightPromises.get(key) || Promise.resolve({ ok: false, error: 'inflight' });
  }
  inflight.add(key);

  const promise = (async () => {
    const fields = Object.assign({}, payload || {}, { action });
    if (captureId) fields.captureId = captureId;
    const nativeTimeout = (action === 'sync' || action === 'ping') ? 2500 : 6000;
    const nativeResult = await nativeRequest(action, fields, nativeTimeout);
    let result;
    if (nativeResult && nativeResult.ok) {
      activeTransport = 'native';
      result = nativeResult;
    } else if (action === 'sync') {
      const synced = await httpSync();
      if (synced && synced.ok !== false) {
        activeTransport = 'http';
        result = synced;
      } else {
        activeTransport = 'none';
        result = synced || { ok: false, error: 'sync failed' };
      }
    } else if (action === 'ping' || action === 'status') {
      result = await httpRequest('/ping', { method: 'GET', timeoutMs: 3000 });
      activeTransport = (result && result.ok) ? 'http' : 'none';
    } else {
      result = await httpRequest(PATHS[action] || ('/' + action), {
        method: 'POST', body: payload
      });
      activeTransport = (result && result.ok) ? 'http' : 'none';
    }
    recordCaptureResult(action, payload, result);
    return result;
  })();

  inflightPromises.set(key, promise);
  const clear = () => { inflight.delete(key); inflightPromises.delete(key); };
  promise.then(clear, clear);
  return promise;
}

/* ------------------------------------------------------------------ */
/* capture DTO + helpers                                               */
/* ------------------------------------------------------------------ */

function newCaptureId() {
  return 'mydm-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}

function cleanFileName(name) {
  return String(name || '')
    .replace(/[<>:"\\|?*\x00-\x1f]/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 140);
}

function guessExtension(url, mime) {
  const path = String(url || '').split('?')[0].split('#')[0];
  const m = path.match(/\.(mp4|webm|mkv|mov|avi|flv|m4v|mp3|m4a|wav|ogg|m3u8|mpd)$/i);
  if (m) return m[1].toLowerCase();
  if (mime && /audio/i.test(mime)) return 'mp3';
  if (mime && /video/i.test(mime)) return 'mp4';
  return 'mp4';
}

function buildCapture(o) {
  const dto = {
    captureId: o.captureId || newCaptureId(),
    method: String(o.method || 'GET').toUpperCase(),
    url: o.url || '',
    originalUrl: o.originalUrl || '',
    sourceUrl: o.sourceUrl || '',
    referer: o.referer || '',
    tabUrl: o.tabUrl || '',
    tabTitle: o.tabTitle || '',
    filename: cleanFileName(o.filename || ''),
    mimeType: o.mimeType || '',
    fileSize: (typeof o.fileSize === 'number' && isFinite(o.fileSize)) ? o.fileSize : undefined,
    status: (typeof o.status === 'number') ? o.status : undefined,
    resourceType: o.resourceType || '',
    requestHeaders: o.requestHeaders || {},
    responseHeaders: o.responseHeaders || {},
    cookies: o.cookies || undefined,
    observed: !!o.observed,
    manual: !!o.manual
  };
  if (o.manifestBody) dto.manifestBody = o.manifestBody;
  if (o.frameUrl) dto.frameUrl = o.frameUrl;
  if (typeof o.frameId === 'number') dto.frameId = o.frameId;
  if (o.manifestUrl) dto.manifestUrl = o.manifestUrl;
  if (typeof o.segmentCount === 'number') dto.segmentCount = o.segmentCount;
  return dto;
}

function manualHeaders(referer) {
  const h = {};
  try {
    if (typeof navigator !== 'undefined' && navigator.userAgent) h['User-Agent'] = navigator.userAgent;
  } catch (e) { /* ignore */ }
  if (referer) h['Referer'] = referer;
  return h;
}

async function cookieHeader(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => c.name + '=' + c.value).join('; ');
  } catch (e) { return ''; }
}

let notificationsPermission = 'unknown'; // 'unknown' | 'granted' | 'denied'

async function ensureNotificationsPermission() {
  if (notificationsPermission === 'granted') return true;
  if (notificationsPermission === 'denied') return false;
  let granted = false;
  try {
    const perms = chrome.permissions;
    if (perms && typeof perms.request === 'function') {
      granted = await new Promise((resolve) => {
        let settled = false;
        const done = (ok) => { if (!settled) { settled = true; resolve(!!ok); } };
        try {
          const maybe = perms.request({ permissions: ['notifications'] }, done);
          if (maybe && typeof maybe.then === 'function') {
            maybe.then((ok) => done(ok), () => done(false));
          }
        } catch (e) { done(false); }
      });
    }
  } catch (e) { granted = false; }
  notificationsPermission = granted ? 'granted' : 'denied';
  return granted;
}

async function notify(message) {
  try {
    if (!(await ensureNotificationsPermission())) return;
    if (!chrome.notifications || typeof chrome.notifications.create !== 'function') return;
    await chrome.notifications.create({
      type: 'basic',
      iconUrl: chrome.runtime.getURL('icons/icon48.png'),
      title: 'MyDM',
      message
    });
  } catch (e) { /* optional */ }
}

async function checkIncognitoAccess() {
  let allowed = false;
  try {
    const ext = chrome.extension;
    if (ext && typeof ext.isAllowedIncognitoAccess === 'function') {
      allowed = !!(await ext.isAllowedIncognitoAccess());
    }
  } catch (e) { allowed = false; }
  try { await chrome.storage.local.set({ incognitoAllowed: allowed }); } catch (e) { /* ignore */ }
  return allowed;
}

async function setDownloadsShelf(visible) {
  try {
    const ui = chrome.downloads && chrome.downloads.ui;
    if (!ui || typeof ui.setUiOptions !== 'function') return;
    await ui.setUiOptions(visible ? { enabled: true } : { enabled: false, path: '' });
  } catch (e) { /* shelf unavailable */ }
}

async function tabContext(tabId, fallbackUrl) {
  let tabUrl = fallbackUrl || '';
  let tabTitle = '';
  if (typeof tabId === 'number' && tabId >= 0) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab) {
        tabUrl = tab.url || tabUrl;
        tabTitle = tab.title || '';
      }
    } catch (e) { /* tab may be gone */ }
  }
  return { tabUrl, tabTitle };
}

/* Explicit, unobserved enqueue (context menu, popup, content script, bulk). */
async function enqueueManual(options) {
  const u = parseUrl(options.url);
  if (!u) return { ok: false, error: 'unsupported URL' };
  const ref = options.referer || options.pageUrl || options.tabUrl || '';
  const ctx = await tabContext(options.tabId, ref);
  const filename = options.filename ||
    ((options.title ? cleanFileName(options.title) + '.' + guessExtension(u.href, options.mime) : ''));
  const dto = buildCapture({
    method: 'GET',
    url: u.href,
    sourceUrl: ctx.tabUrl || options.pageUrl || ref || u.href,
    referer: options.frameUrl || ref,
    tabUrl: ctx.tabUrl || ref,
    tabTitle: ctx.tabTitle || options.tabTitle || '',
    frameUrl: options.frameUrl || '',
    filename,
    mimeType: options.mime || '',
    requestHeaders: manualHeaders(options.frameUrl || ref),
    cookies: await cookieHeader(u.href),
    observed: false,
    manual: true
  });
  const result = await postToApp('enqueue', dto);
  if (result && result.ok) await notify('Queued in MyDM');
  return result;
}

async function syncWithApp() {
  await loadPolicy();
  const native = await nativeRequest('sync', { action: 'sync' }, 2500);
  let data = (native && native.ok) ? native : null;
  if (data) {
    activeTransport = 'native';
  } else {
    data = await httpSync();
    activeTransport = (data && data.ok !== false) ? 'http' : 'none';
  }
  if (!data || data.ok === false) {
    markDisconnected();
    return false;
  }
  await savePolicy(data);
  return true;
}

/* ------------------------------------------------------------------ */
/* automatic browser-download takeover                                 */
/* ------------------------------------------------------------------ */

chrome.downloads.onCreated.addListener((item) => {
  // Evidence-based takeover happens in onDeterminingFilename only.  This is
  // for a lightweight visual badge/logging and must never enqueue or cancel.
  try {
    chrome.action.setBadgeText({ text: '↓' });
    setTimeout(() => {
      try { chrome.action.setBadgeText({ text: '' }); } catch (e) { /* ignore */ }
    }, 2500);
  } catch (e) { /* ignore */ }
  void item;
});

chrome.downloads.onDeterminingFilename.addListener((download, suggest) => {
  // Call suggest exactly once, on every path, before any async work.
  let suggested = false;
  const doSuggest = (value) => {
    if (suggested) return;
    suggested = true;
    try { suggest(value); } catch (e) { /* ignore */ }
  };
  doSuggest();

  (async () => {
    try {
      const pol = await getPolicy();
      const userEnabled = (await chrome.storage.local.get({ captureDownloads: true })).captureDownloads;
      if (!userEnabled || !pol.enabled || !pol.connected) return;

      const url = download.finalUrl || download.url;
      if (!parseUrl(url)) return;
      if (isBlocked(url, pol)) return;

      const candidate = RequestWatcher.find(url) || RequestWatcher.find(download.url);
      if (!candidate) return;

      const filename = cleanFileName(
        (download.filename || '').split(/[\\/]/).pop() || '');
      if (!allowedByExtension(filename, url, pol.allowed_extensions)) return;

      const frameUrl = candidate.frameUrl || '';
      const ctx = await tabContext(candidate.tabId, download.referrer || candidate.initiator);
      const dto = buildCapture({
        captureId: newCaptureId(),
        method: candidate.method || 'GET',
        url: candidate.url || url,
        originalUrl: (candidate.originUrl && candidate.originUrl !== url) ? candidate.originUrl : '',
        sourceUrl: candidate.initiator || ctx.tabUrl || frameUrl || download.referrer || '',
        referer: frameUrl || download.referrer || (candidate.requestHeaders && candidate.requestHeaders.Referer) || '',
        tabUrl: ctx.tabUrl || download.referrer || '',
        tabTitle: ctx.tabTitle || '',
        frameUrl,
        frameId: candidate.frameId,
        filename,
        mimeType: download.mime || '',
        fileSize: download.fileSize,
        status: candidate.status,
        resourceType: candidate.resourceType,
        requestHeaders: candidate.requestHeaders || {},
        responseHeaders: candidate.responseHeaders || {},
        cookies: candidate.cookies,
        observed: true,
        manual: false
      });

      const result = await postToApp('enqueue', dto);
      if (!result || !result.ok) return; // app offline: leave browser in control

      // Surface incognito availability without dropping incognito captures.
      await checkIncognitoAccess();

      // Re-check Chrome state before cancelling: the browser may have finished.
      let current = null;
      try {
        const found = await chrome.downloads.search({ id: download.id });
        current = found && found[0];
      } catch (e) { /* ignore */ }
      if (!current || current.state === 'complete' || current.state === 'interrupted') return;

      let shelfHidden = false;
      try {
        await setDownloadsShelf(false);
        shelfHidden = true;
        try {
          await chrome.downloads.cancel(download.id);
          await chrome.downloads.erase({ id: download.id });
        } catch (e) { /* already finished */ }
        await notify('Download handed to MyDM');
      } finally {
        if (shelfHidden) await setDownloadsShelf(true);
      }
    } catch (e) { /* never interfere with the browser download */ }
  })();
});

/* ------------------------------------------------------------------ */
/* passive media detection                                             */
/* ------------------------------------------------------------------ */

const MEDIA_EXT = /\.(mp4|webm|mkv|mov|avi|flv|m4v|mp3|m4a|aac|wav|ogg|opus|m3u8|mpd)\/?(?:[?#]|$)/i;
const SEGMENT_EXT = /\.(ts|m4s|seg|ismt|cmfv|cmfa|cmft|vtt)(?:[?#]|$)/i;
const NOISE_PATH = /(?:^|\/)(api|ajax|rest|graphql|xhr|telemetry|analytics|beacon)(?:\/|$)/i;
const mediaSeen = new Map();

function viableMedia(url, contentType) {
  const u = parseUrl(url);
  if (!u) return false;
  if (SEGMENT_EXT.test(u.pathname) || SEGMENT_EXT.test(u.href)) return false;
  if (NOISE_PATH.test(u.pathname)) return false;
  const ct = String(contentType || '').toLowerCase();
  if (ct && (/^(video|audio)\//.test(ct) || /mpegurl|dash\+xml/i.test(ct))) return true;
  return MEDIA_EXT.test(u.pathname) || MEDIA_EXT.test(u.pathname + u.search);
}

function seenMedia(tabId, url) {
  const key = tabId + '|' + url;
  const now = Date.now();
  for (const [k, t] of mediaSeen) {
    if (now - t > 60000 || mediaSeen.size > 600) mediaSeen.delete(k);
  }
  if (mediaSeen.has(key)) return true;
  mediaSeen.set(key, now);
  return false;
}

/* Pair a stream manifest with the segments requested for it, per tab. A
 * segment URL alone is meaningless to the desktop app; the manifest gives
 * the media plan its entry point. Bounded and short-lived. */
const mediaPairs = new Map(); // tabId -> { manifestUrl, segments: Set, time }
const MEDIA_PAIR_TTL = 60000;

function currentMediaPair(tabId) {
  const entry = mediaPairs.get(tabId);
  if (!entry) return null;
  if (Date.now() - entry.time > MEDIA_PAIR_TTL) {
    mediaPairs.delete(tabId);
    return null;
  }
  return entry;
}

function noteMediaRequest(tabId, url, contentType) {
  if (typeof tabId !== 'number' || tabId < 0) return null;
  const now = Date.now();
  let entry = currentMediaPair(tabId);
  const manifestType = /mpegurl|dash\+xml/i.test(String(contentType || ''));
  if (/\.(m3u8|mpd)(?:[?#]|$)/i.test(url) || manifestType) {
    entry = { manifestUrl: url, segments: new Set(), time: now };
    mediaPairs.set(tabId, entry);
  } else if (entry && SEGMENT_EXT.test(url)) {
    if (entry.segments.size < 500) entry.segments.add(url.split(/[?#]/)[0]);
    entry.time = now;
  }
  return entry;
}

try {
  chrome.webRequest.onHeadersReceived.addListener((details) => {
    if (typeof details.tabId !== 'number' || details.tabId < 0) return;
    if (details.statusCode < 200 || details.statusCode >= 300) return;
    if (String(details.method || 'GET').toUpperCase() !== 'GET') return;
    if (!parseUrl(details.url)) return;

    (async () => {
      try {
        const pol = await getPolicy();
        if (isBlocked(details.url, pol)) return;
        let contentType = '';
        const h = (details.responseHeaders || []).find(
          (x) => x && String(x.name).toLowerCase() === 'content-type');
        if (h) contentType = String(h.value || '');
        const pair = noteMediaRequest(details.tabId, details.url, contentType);
        if (!pair) return;
        if (!viableMedia(details.url, contentType)) return;
        if (seenMedia(details.tabId, details.url)) return;
        // No response body is ever forwarded to the content script.
        await chrome.tabs.sendMessage(details.tabId, {
          type: 'mediaDetected',
          url: details.url,
          contentType,
          manifestUrl: pair.manifestUrl,
          segmentCount: pair.segments.size,
          observed: true
        });
      } catch (e) { /* tab may be gone */ }
    })();
  }, { urls: ['<all_urls>'] }, ['responseHeaders']);
} catch (e) { /* webRequest unavailable */ }

/* ------------------------------------------------------------------ */
/* HLS body bridge (opt-in, bounded, paired with observed response)     */
/* ------------------------------------------------------------------ */

const hlsBodies = new Map();
const HLS_CAP = 20;
const HLS_TTL = 60000;

function bodySignature(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function storeHlsBody(tabId, url, body) {
  const u = parseUrl(url);
  if (!u || typeof body !== 'string') return;
  const text = body.slice(0, 256 * 1024);
  if (!text.startsWith('#EXTM3U')) return;
  const now = Date.now();
  for (const [key, value] of hlsBodies) {
    if (now - value.time > HLS_TTL || hlsBodies.size >= HLS_CAP) hlsBodies.delete(key);
  }
  hlsBodies.set(tabId + '|' + u.href, {
    tabId, url: u.href, body: text, sig: bodySignature(text), time: now
  });
}

async function tryPairHls(tabId, url) {
  const u = parseUrl(url);
  if (!u) return;
  const key = tabId + '|' + u.href;
  const stored = hlsBodies.get(key);
  if (!stored) return;
  if (bodySignature(stored.body) !== stored.sig) { hlsBodies.delete(key); return; }
  const observed = RequestWatcher.findObserved(tabId, u.href);
  if (!observed) return; // never relay a body without a real 2xx response
  hlsBodies.delete(key); // one-shot

  const ctx = await tabContext(tabId, observed.initiator || '');
  const pair = currentMediaPair(tabId);
  const dto = buildCapture({
    captureId: newCaptureId(),
    method: observed.method || 'GET',
    url: observed.url || u.href,
    manifestUrl: (pair && pair.manifestUrl) || u.href,
    segmentCount: pair ? pair.segments.size : 0,
    originalUrl: (observed.originUrl && observed.originUrl !== u.href) ? observed.originUrl : '',
    sourceUrl: observed.initiator || observed.originUrl || ctx.tabUrl,
    referer: (observed.requestHeaders && observed.requestHeaders.Referer) || ctx.tabUrl || '',
    tabUrl: ctx.tabUrl,
    tabTitle: ctx.tabTitle,
    filename: '',
    mimeType: 'application/vnd.apple.mpegurl',
    status: observed.status,
    resourceType: observed.resourceType,
    requestHeaders: observed.requestHeaders || {},
    responseHeaders: observed.responseHeaders || {},
    cookies: observed.cookies,
    manifestBody: stored.body,
    observed: true,
    manual: false
  });

  const mediaResult = await postToApp('media', dto);
  if (!mediaResult || !mediaResult.ok) {
    // /media is optional on older app versions; enrich a normal enqueue with
    // the same captureId so retries stay idempotent.
    await postToApp('enqueue', dto);
  }
}

function matchPatternForSite(site) {
  const host = hostOf(site);
  if (!host || /[^a-z0-9.\-]/.test(host)) return null;
  return '*://*.' + host + '/*';
}

async function configureHlsHook() {
  const scripting = chrome.scripting;
  if (!scripting || !scripting.registerContentScripts) return;
  let enabled = false;
  try {
    const s = await chrome.storage.local.get({ hlsBridge: false });
    enabled = !!s.hlsBridge;
  } catch (e) { /* ignore */ }
  const pol = await getPolicy();
  if (pol.enabled === false) enabled = false;

  let existing = [];
  try {
    existing = await scripting.getRegisteredContentScripts({ ids: ['mydm-hls-hook'] });
  } catch (e) { /* ignore */ }

  if (!enabled) {
    if (existing.length) {
      try { await scripting.unregisterContentScripts({ ids: ['mydm-hls-hook'] }); } catch (e) { /* ignore */ }
    }
    return;
  }

  const excludeMatches = [];
  for (const site of (pol.blocked_sites || [])) {
    const pattern = matchPatternForSite(site);
    if (pattern && excludeMatches.indexOf(pattern) === -1) excludeMatches.push(pattern);
  }
  const desired = {
    id: 'mydm-hls-hook',
    matches: ['http://*/*', 'https://*/*'],
    js: ['hls-hook.js'],
    runAt: 'document_start',
    allFrames: true,
    world: 'MAIN'
  };
  if (excludeMatches.length) desired.excludeMatches = excludeMatches;

  const current = existing[0];
  if (current && current.js && current.js.length === 1 && current.js[0] === 'hls-hook.js' &&
      current.world === 'MAIN' && current.allFrames === true &&
      JSON.stringify((current.excludeMatches || []).slice().sort()) ===
        JSON.stringify((desired.excludeMatches || []).slice().sort())) {
    return;
  }
  try { await scripting.unregisterContentScripts({ ids: ['mydm-hls-hook'] }); } catch (e) { /* ignore */ }
  try { await scripting.registerContentScripts([desired]); } catch (e) { /* feature unavailable */ }
}

/* ------------------------------------------------------------------ */
/* bulk enqueue (manual, bounded)                                      */
/* ------------------------------------------------------------------ */

async function mapLimited(items, limit, fn) {
  const out = new Array(items.length);
  let index = 0;
  const workers = [];
  const count = Math.min(limit, items.length);
  for (let w = 0; w < count; w++) {
    workers.push((async () => {
      while (index < items.length) {
        const i = index++;
        out[i] = await fn(items[i], i);
      }
    })());
  }
  await Promise.all(workers);
  return out;
}

async function bulkEnqueue(items, tabUrl, tabTitle) {
  const safeItems = (Array.isArray(items) ? items : []).slice(0, 200);
  const pol = await getPolicy();
  const dtos = await mapLimited(safeItems, 8, async (item) => {
    const u = parseUrl(item && item.url);
    if (!u || isBlocked(u.href, pol)) return null;
    return buildCapture({
      method: 'GET',
      url: u.href,
      sourceUrl: tabUrl || u.href,
      referer: tabUrl || '',
      tabUrl: tabUrl || '',
      tabTitle: tabTitle || '',
      filename: item.filename || cleanFileName(item.title || '') ||
        u.pathname.split('/').pop() || '',
      mimeType: item.mimeType || '',
      requestHeaders: manualHeaders(tabUrl),
      cookies: await cookieHeader(u.href),
      observed: false,
      manual: true
    });
  });
  const valid = dtos.filter(Boolean);
  if (!valid.length) return { ok: false, results: [], count: 0 };
  const result = await postToApp('batch', {
    items: valid, tabUrl: tabUrl || '', tabTitle: tabTitle || ''
  });
  const detailed = (result && Array.isArray(result.results)) ? result.results : null;
  const results = valid.map((dto, i) => detailed && detailed[i] ?
    detailed[i] : { ok: !!(result && result.ok), url: dto.url });
  return {
    ok: !!(result && result.ok),
    results,
    count: valid.length
  };
}

/* ------------------------------------------------------------------ */
/* messages from content scripts, popup and bulk page                  */
/* ------------------------------------------------------------------ */

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message !== 'object') {
    sendResponse({ ok: false });
    return;
  }
  (async () => {
    try {
      const senderTab = sender && sender.tab;
      const pageUrl = message.pageUrl || (senderTab && senderTab.url) || '';
      switch (message.type) {
        case 'download': {
          const result = await enqueueManual({
            url: message.url,
            filename: message.filename,
            title: message.title,
            mime: message.mime,
            referer: senderTab && senderTab.url ? senderTab.url : pageUrl,
            pageUrl,
            tabId: senderTab && senderTab.id
          });
          sendResponse(result);
          break;
        }
        case 'showFileInfo': {
          const u = parseUrl(message.url);
          if (!u) { sendResponse({ ok: false, error: 'unsupported URL' }); break; }
          const filename = cleanFileName(message.title || '') + '.' +
            guessExtension(u.href, message.mime);
          const result = await postToApp('fileInfo', {
            url: u.href,
            title: message.title || '',
            filename,
            mime: message.mime || '',
            referer: pageUrl,
            source_url: pageUrl,
            cookies: await cookieHeader(u.href),
            page_url: pageUrl
          });
          sendResponse(result);
          break;
        }
        case 'streamSizes': {
          const result = await postToApp('streamSizes', {
            url: message.url,
            referer: pageUrl
          });
          sendResponse(result);
          break;
        }
        case 'probeSizes': {
          const result = await postToApp('probe', {
            urls: Array.isArray(message.urls) ? message.urls.slice(0, 100) : [],
            referer: pageUrl
          });
          sendResponse(result);
          break;
        }
        case 'downloadAll': {
          const items = (Array.isArray(message.items) ? message.items : []).map((c) => ({
            url: c.url,
            title: c.title,
            mimeType: c.mime,
            filename: c.filename
          }));
          const result = await bulkEnqueue(items, pageUrl, senderTab && senderTab.title || '');
          sendResponse(result);
          break;
        }
        case 'bulkDownload': {
          const result = await bulkEnqueue(
            message.items, message.tabUrl || '', message.tabTitle || '');
          sendResponse(result);
          break;
        }
        case 'hlsBody': {
          const tabId = (senderTab && senderTab.id) ||
            (typeof message.tabId === 'number' ? message.tabId : -1);
          storeHlsBody(tabId, message.url, message.body);
          tryPairHls(tabId, message.url);
          sendResponse({ ok: true });
          break;
        }
        case 'ping': {
          const result = await postToApp('ping', {});
          sendResponse(result);
          break;
        }
        case 'status': {
          // Refresh instead of trusting the last worker start, then read the
          // queue counts from the host's status action.
          const connected = await syncWithApp();
          let counts = null;
          const info = await nativeRequest('status', { action: 'status' }, 2500);
          if (info && info.ok) {
            counts = { queued: info.queued || 0, active: info.active || 0,
                       completed: info.completed || 0 };
          }
          const pol = await getPolicy();
          const local = await chrome.storage.local.get({ incognitoAllowed: false });
          sendResponse({ ok: connected, connected: !!pol.connected,
                         transport: activeTransport,
                         appVersion: pol.appVersion || '',
                         incognitoAllowed: !!local.incognitoAllowed,
                         counts });
          break;
        }
        case 'getPolicy': {
          sendResponse(await getPolicy());
          break;
        }
        default:
          sendResponse({ ok: false, error: 'unknown message' });
      }
    } catch (e) {
      sendResponse({ ok: false, error: 'internal error' });
    }
  })();
  return true;
});

/* ------------------------------------------------------------------ */
/* menus, commands, install/update, startup                            */
/* ------------------------------------------------------------------ */

function ensureContextMenus() {
  const menus = [
    {
      id: 'mydm-download',
      title: 'Download with MyDM',
      contexts: ['link', 'video', 'audio', 'selection', 'page', 'image']
    },
    {
      id: 'mydm-grab-all',
      title: 'Grab all links with MyDM',
      contexts: ['page', 'link', 'selection']
    }
  ];
  for (const menu of menus) {
    try { chrome.contextMenus.create(menu); } catch (e) { /* already exists */ }
  }
}

chrome.runtime.onInstalled.addListener(async (details) => {
  try {
    if (details.reason === 'install') {
      const defaults = {
        appUrl: DEFAULT_APP_URL,
        captureDownloads: true,
        detectMedia: true,
        hlsBridge: false
      };
      const current = await chrome.storage.local.get(Object.keys(defaults));
      const merged = {};
      for (const key of Object.keys(defaults)) {
        merged[key] = (current[key] === undefined) ? defaults[key] : current[key];
      }
      await chrome.storage.local.set(merged);
    }
  } catch (e) { /* ignore */ }
  ensureContextMenus();
});

chrome.runtime.onStartup.addListener(() => {
  ensureContextMenus();
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== 'local') return;
  if (changes.hlsBridge || changes.capturePolicy) {
    configureHlsHook();
  }
  if (changes.appUrl) {
    syncWithApp();
  }
});

async function openBulkPicker() {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id) return;
    await chrome.tabs.create({
      url: chrome.runtime.getURL('bulk.html') + '?tabId=' + encodeURIComponent(tab.id)
    });
  } catch (e) { /* ignore */ }
}

try {
  chrome.commands.onCommand.addListener((command) => {
    if (command === 'grab-all-links') openBulkPicker();
  });
} catch (e) { /* commands unavailable */ }

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId === 'mydm-grab-all') {
    await openBulkPicker();
    return;
  }
  if (info.menuItemId !== 'mydm-download') return;
  const url = info.linkUrl || info.srcUrl ||
    (info.selectionText && /^https?:\/\//i.test(info.selectionText.trim())
      ? info.selectionText.trim() : null) ||
    (tab && tab.url);
  if (!url) return;
  await enqueueManual({
    url,
    filename: info.linkUrl ? '' : undefined,
    referer: tab && tab.url,
    pageUrl: tab && tab.url,
    tabId: tab && tab.id
  });
});

/* ------------------------------------------------------------------ */
/* startup                                                             */
/* ------------------------------------------------------------------ */

async function initialize() {
  ensureContextMenus();
  await loadPolicy();
  markDisconnected(); // always re-check availability after a worker restart
  await checkIncognitoAccess();
  await syncWithApp();
  await configureHlsHook();
}

initialize();
