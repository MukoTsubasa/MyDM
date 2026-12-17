/* MyDM observed-request evidence.
 *
 * Correlates onSendHeaders -> onHeadersReceived by requestId and keeps a
 * bounded, short-lived cache of successful GET responses that could be
 * browser downloads.  All state is in memory and expires after 60 seconds;
 * nothing here survives a service-worker restart (the worker re-registers
 * these listeners on every start).
 *
 * Never log request URLs, headers or cookies from this module.
 */
const RequestWatcher = (() => {
  'use strict';

  const TTL_MS = 60000;
  const CAP = 200;
  const DOWNLOAD_TYPES = new Set(['main_frame', 'sub_frame', 'other', 'object']);

  // Only generic, non-credential headers are forwarded to the desktop app.
  const SAFE_REQUEST = new Set([
    'accept', 'accept-language', 'accept-encoding', 'content-type',
    'user-agent', 'referer', 'origin', 'x-requested-with', 'range',
    'if-modified-since', 'if-none-match', 'cache-control', 'pragma',
    'upgrade-insecure-requests', 'sec-fetch-site', 'sec-fetch-mode',
    'sec-fetch-dest', 'sec-fetch-user'
  ]);
  const SAFE_RESPONSE = new Set([
    'content-type', 'content-length', 'content-disposition', 'last-modified',
    'etag', 'accept-ranges', 'content-range', 'cache-control', 'content-encoding'
  ]);

  const candidates = new Map(); // url -> record
  const byId = new Map();       // requestId -> record (in-flight chain)
  let started = false;

  function httpUrl(url) {
    try {
      const u = new URL(url);
      if (u.protocol === 'http:' || u.protocol === 'https:') return u.href;
    } catch (e) { /* ignore */ }
    return '';
  }

  function splitHeaders(list, allow) {
    const headers = {};
    let cookies = '';
    for (const h of list || []) {
      if (!h || !h.name) continue;
      const name = String(h.name);
      const lower = name.toLowerCase();
      const value = h.value == null ? '' : String(h.value);
      if (lower === 'cookie') { cookies = value; continue; }
      if (allow.has(lower)) headers[name] = value;
    }
    return { headers, cookies };
  }

  function sweep(now) {
    for (const [key, rec] of candidates) {
      if (now - rec.time > TTL_MS) candidates.delete(key);
    }
    for (const [key, rec] of byId) {
      if (now - rec.time > TTL_MS) byId.delete(key);
    }
  }

  function store(url, rec) {
    const now = Date.now();
    sweep(now);
    const clean = Object.assign({}, rec, { url, time: now });
    candidates.set(url, clean);
    // Redirect origin stays resolvable to the same evidence as the final URL.
    if (rec.originUrl && rec.originUrl !== url) {
      candidates.set(rec.originUrl, clean);
    }
    while (candidates.size > CAP) {
      const oldest = candidates.keys().next().value;
      candidates.delete(oldest);
    }
  }

  function onSend(details) {
    try {
      if (!DOWNLOAD_TYPES.has(details.type || '')) return;
      const now = Date.now();
      let rec = byId.get(details.requestId);
      if (!rec) {
        rec = {
          requestId: details.requestId,
          method: details.method || 'GET',
          originUrl: details.url,
          urlChain: [],
          url: details.url,
          requestHeaders: {},
          cookies: undefined,
          tabId: (typeof details.tabId === 'number' ? details.tabId : -1),
          frameId: (typeof details.frameId === 'number' ? details.frameId : -1),
          parentFrameId: (typeof details.parentFrameId === 'number' ? details.parentFrameId : -1),
          frameUrl: details.documentUrl || '',
          initiator: details.initiator || '',
          resourceType: details.type || '',
          status: 0,
          responseHeaders: {},
          time: now
        };
        byId.set(details.requestId, rec);
      }
      rec.method = details.method || rec.method;
      if (typeof details.tabId === 'number') rec.tabId = details.tabId;
      if (typeof details.frameId === 'number') rec.frameId = details.frameId;
      if (typeof details.parentFrameId === 'number') rec.parentFrameId = details.parentFrameId;
      if (details.documentUrl) rec.frameUrl = details.documentUrl;
      if (details.initiator) rec.initiator = details.initiator;
      if (details.type) rec.resourceType = details.type;
      if (rec.url !== details.url) {
        rec.urlChain.push(details.url);
        rec.url = details.url;
      }
      const parsed = splitHeaders(details.requestHeaders, SAFE_REQUEST);
      rec.requestHeaders = parsed.headers;
      if (parsed.cookies) rec.cookies = parsed.cookies;
      rec.time = now;
    } catch (e) { /* never break the webRequest pipeline */ }
  }

  function onHeaders(details) {
    try {
      const rec = byId.get(details.requestId);
      if (!rec) return; // require onSendHeaders evidence for a replayable GET
      rec.url = details.url;
      if (details.type) rec.resourceType = details.type;
      if (typeof details.frameId === 'number') rec.frameId = details.frameId;
      if (typeof details.parentFrameId === 'number') rec.parentFrameId = details.parentFrameId;
      if (details.documentUrl) rec.frameUrl = details.documentUrl;
      rec.status = details.statusCode || 0;
      const parsed = splitHeaders(details.responseHeaders, SAFE_RESPONSE);
      rec.responseHeaders = parsed.headers;
      rec.time = Date.now();

      const isGet = (rec.method || 'GET').toUpperCase() === 'GET';
      const is2xx = rec.status >= 200 && rec.status < 300;
      const isDownloadType = DOWNLOAD_TYPES.has(rec.resourceType);
      if (is2xx && isGet && isDownloadType && httpUrl(details.url)) {
        store(rec.url, rec);
        byId.delete(details.requestId);
      } else if (rec.status >= 300 && rec.status < 400) {
        // Keep the chain: the final response may still be a 2xx download.
      } else {
        byId.delete(details.requestId);
      }
    } catch (e) { /* ignore */ }
  }

  function onDone(details) {
    try { byId.delete(details.requestId); } catch (e) { /* ignore */ }
  }

  function addSendListener() {
    try {
      chrome.webRequest.onSendHeaders.addListener(
        onSend, { urls: ['<all_urls>'] }, ['requestHeaders', 'extraHeaders']);
    } catch (e) {
      try {
        chrome.webRequest.onSendHeaders.addListener(
          onSend, { urls: ['<all_urls>'] }, ['requestHeaders']);
      } catch (e2) { /* webRequest unavailable */ }
    }
  }

  function addHeadersListener() {
    try {
      chrome.webRequest.onHeadersReceived.addListener(
        onHeaders, { urls: ['<all_urls>'] }, ['responseHeaders', 'extraHeaders']);
    } catch (e) {
      try {
        chrome.webRequest.onHeadersReceived.addListener(
          onHeaders, { urls: ['<all_urls>'] }, ['responseHeaders']);
      } catch (e2) { /* webRequest unavailable */ }
    }
  }

  function start() {
    if (started) return;
    started = true;
    addSendListener();
    addHeadersListener();
    try {
      chrome.webRequest.onCompleted.addListener(onDone, { urls: ['<all_urls>'] });
      chrome.webRequest.onErrorOccurred.addListener(onDone, { urls: ['<all_urls>'] });
    } catch (e) { /* optional cleanup */ }
  }

  function find(url) {
    const key = httpUrl(url);
    if (!key) return null;
    const rec = candidates.get(key);
    if (!rec) return null;
    if (Date.now() - rec.time > TTL_MS) { candidates.delete(key); return null; }
    return rec;
  }

  function findObserved(tabId, url) {
    const rec = find(url);
    if (!rec) return null;
    if (tabId != null && tabId >= 0 && rec.tabId !== tabId) return null;
    if (rec.status < 200 || rec.status >= 300) return null;
    if ((rec.method || 'GET').toUpperCase() !== 'GET') return null;
    return rec;
  }

  return { start, find, findObserved };
})();
