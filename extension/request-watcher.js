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
  // Media elements and XHR/fetch-delivered media are real downloads too.
  // CAP/TTL below stay unchanged (bounded in-memory evidence only).
  const DOWNLOAD_TYPES = new Set([
    'main_frame', 'sub_frame', 'other', 'object', 'media', 'xmlhttprequest'
  ]);

  // Only generic, non-credential headers are forwarded to the desktop app.
  // Range is deliberately absent: a captured partial Range (bytes=N-) must
  // never be replayed -- the native transfer generates its own range.
  const SAFE_REQUEST = new Set([
    'accept', 'accept-language', 'accept-encoding', 'content-type',
    'user-agent', 'referer', 'origin', 'x-requested-with',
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

  // Only generic, non-credential headers are inspected for a size hint.
  // Header names are case-insensitive, so keys are normalised first.
  // A 206 (partial) response is exact ONLY with a well-formed
  // Content-Range "bytes start-end/total" whose total covers the range;
  // its Content-Length is the partial byte count, never the full size.
  // For other statuses Content-Length is exact only for an unencoded
  // (identity) representation: a compressed length is the wire size, not
  // the decoded file size, and this watcher has no reliable totalBytes.
  function sizeFromHeaders(headers, status, url) {
    if (!headers) return null;
    const h = {};
    for (const key of Object.keys(headers)) h[key.toLowerCase()] = headers[key];
    // A media/manifest URL answered with an HTML/JSON/plain-text error body
    // must not contribute its tiny Content-Length as an exact size.
    const contentType = String(h['content-type'] || '');
    if (url && contentType && typeof MyDMClassify !== 'undefined' && MyDMClassify &&
        MyDMClassify.isDocumentMime(contentType) &&
        (MyDMClassify.hasMediaExt(url) || MyDMClassify.isManifestUrl(url))) return null;
    const range = String(h['content-range'] || '').trim();
    const m = /^bytes\s+(\d+)\s*-\s*(\d+)\s*\/\s*(\d+|\*)$/i.exec(range);
    if (m && m[3] !== '*') {
      const start = Number(m[1]), end = Number(m[2]), total = Number(m[3]);
      if (isFinite(start) && isFinite(end) && isFinite(total) &&
          total > 0 && end >= start && total >= end + 1) {
        return { size: total, sizeKind: 'EXACT' };
      }
    }
    if (status === 206) return null;
    const encoding = String(h['content-encoding'] || '').trim().toLowerCase();
    if (encoding && encoding !== 'identity') return null;
    const lenRaw = String(h['content-length'] || '').trim();
    if (/^\d+$/.test(lenRaw)) {
      const n = Number(lenRaw);
      if (isFinite(n) && n > 0) return { size: n, sizeKind: 'EXACT' };
    }
    return null;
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
          // First (origin) leg, kept intact across redirects: a replay of the
          // original GET needs the origin's safe headers and cookies, not the
          // CDN leg's. Never overwritten once captured.
          originRequestHeaders: {},
          originCookies: undefined,
          originCaptured: false,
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
      // Capture the origin leg exactly once (the first request of the chain).
      if (!rec.originCaptured && rec.url === rec.originUrl) {
        rec.originCaptured = true;
        rec.originRequestHeaders = parsed.headers;
        rec.originCookies = parsed.cookies;
      }
      rec.time = now;
      // byId is only swept on store(); bound it here as well so a burst of
      // requests whose headers never arrive cannot grow it without limit.
      sweep(now);
      while (byId.size > CAP) byId.delete(byId.keys().next().value);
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
      // Each redirect leg overwrites response headers; drop any size
      // derived from an earlier leg so a 3xx Content-Length can never
      // survive as the final response's exact size.
      rec.size = undefined;
      rec.sizeKind = undefined;
      const sized = sizeFromHeaders(rec.responseHeaders, rec.status, rec.url || details.url);
      if (sized) { rec.size = sized.size; rec.sizeKind = sized.sizeKind; }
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

  // Bounded correlation grace: onDeterminingFilename can occasionally run a
  // few milliseconds before onHeadersReceived commits the final response.
  // Poll a small, fixed number of times; never block the download pipeline.
  function findEventually(url) {
    const hit = find(url);
    if (hit) return Promise.resolve(hit);
    let tries = 0;
    return new Promise((resolve) => {
      const tick = () => {
        const rec = find(url);
        if (rec || ++tries >= 3) return resolve(rec || null);
        setTimeout(tick, 15);
      };
      setTimeout(tick, 15);
    });
  }

  return { start, find, findObserved, findEventually };
})();
