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
importScripts('classify.js');

RequestWatcher.start();

const NATIVE_PREVIEW = chrome.runtime.getManifest().short_name === 'MyDM Native';
const HOST_NAME = NATIVE_PREVIEW ? 'com.mydm.preview.host' : 'com.mydm.host';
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
  // Config-driven capture classification (classify.js). Empty lists keep the
  // built-in defaults, so an older desktop app changes nothing.
  media_exts: [],
  segment_exts: [],
  manifest_exts: [],
  manifest_types: [],
  media_types: [],
  url_patterns: [],
  noise_paths: [],
  appVersion: '',
  policyVersion: 0
};

// Policy fields that configure the shared classifier in the worker, content
// scripts (through the storage mirror) and bulk picker.
const CLASSIFY_FIELDS = ['media_exts', 'segment_exts', 'manifest_exts',
  'manifest_types', 'media_types', 'url_patterns', 'noise_paths'];

let policy = Object.assign({}, DEFAULT_POLICY, { connected: false });
let policyLoaded = false;

/* ------------------------------------------------------------------ */
/* policy snapshot                                                     */
/* ------------------------------------------------------------------ */

function classifyConfigFromPolicy(source) {
  const config = {};
  if (!source || typeof source !== 'object') return config;
  for (const field of CLASSIFY_FIELDS) {
    if (Array.isArray(source[field])) config[field] = source[field].map((v) => String(v == null ? '' : v));
  }
  return config;
}

// Apply the desktop's classification lists to the shared classifier and
// mirror the effective values to storage for the content script and bulk
// picker. Comfortably best-effort: a missing classifier keeps its defaults.
async function applyClassifierPolicy(source) {
  try {
    if (typeof MyDMClassify === 'undefined' || !MyDMClassify) return;
    MyDMClassify.configure(classifyConfigFromPolicy(source));
    const mirror = MyDMClassify.currentConfig();
    await chrome.storage.local.set({ classifyConfig: mirror });
  } catch (e) { /* keep built-in classification */ }
}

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
  await applyClassifierPolicy(policy);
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
  for (const field of CLASSIFY_FIELDS) {
    clean[field] = Array.isArray(data[field]) ? data[field].map((v) => String(v == null ? '' : v)) : [];
  }
  policy = Object.assign({}, clean, { connected: true });
  policyLoaded = true;
  try {
    await chrome.storage.local.set({ capturePolicy: clean });
  } catch (e) { /* ignore */ }
  await applyClassifierPolicy(policy);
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

/* Public-literal guard for browser-originated captures. The worker must
 * never let an automatic browser download be cancelled/replaced by a MyDM
 * job for a loopback/private/link-local literal, nor send explicit UI,
 * bulk, probe or stream requests to one. This is literal-only: host names
 * are NOT resolved here (no DNS in the worker), so names resolving to—or
 * redirecting to—private addresses still depend on native enforcement.
 * Manual LAN downloads inside the desktop app are unaffected. */
function ipv4Octets(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const o = [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])];
  return o.every((n) => n >= 0 && n <= 255) ? o : null;
}

function isNonPublicIPv4(o) {
  const a = o[0], b = o[1];
  if (a === 0) return true;                       // 0.0.0.0/8 "this host"
  if (a === 10) return true;                      // RFC1918
  if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT 100.64/10
  if (a === 127) return true;                     // loopback
  if (a === 169 && b === 254) return true;        // link-local
  if (a === 172 && b >= 16 && b <= 31) return true; // RFC1918
  if (a === 192 && b === 0) return true;          // 192.0.0.0/24 + TEST-NET-1 (192.0.2.0/24)
  if (a === 192 && b === 168) return true;        // RFC1918
  if (a === 198 && (b === 18 || b === 19)) return true; // benchmarking
  if (a === 198 && b === 51 && o[2] === 100) return true; // TEST-NET-2
  if (a === 203 && b === 0 && o[2] === 113) return true;  // TEST-NET-3
  if (a >= 224) return true;                      // multicast/reserved
  return false;
}

function ipv6Groups(host) {
  let s = String(host || '').trim().toLowerCase();
  if (s.startsWith('[') && s.endsWith(']')) s = s.slice(1, -1);
  if (s.includes('%')) return null; // zone-scoped literals are local-only
  const halves = s.split('::');
  if (halves.length > 2) return null;
  const parsePart = (p) => {
    if (p === '') return [];
    const out = [];
    for (const g of p.split(':')) {
      if (!/^[0-9a-f]{1,4}$/.test(g)) return null;
      out.push(parseInt(g, 16));
    }
    return out;
  };
  const left = parsePart(halves[0]);
  if (left == null) return null;
  if (halves.length === 1) return left.length === 8 ? left : null;
  const right = parsePart(halves[1]);
  if (right == null) return null;
  const missing = 8 - left.length - right.length;
  if (missing < 1) return null;
  return left.concat(new Array(missing).fill(0), right);
}

function embeddedIPv4(g6, g7) {
  return [g6 >> 8 & 255, g6 & 255, g7 >> 8 & 255, g7 & 255];
}

function isNonPublicIPv6(host) {
  const g = ipv6Groups(host);
  if (!g) return true; // unparseable colon literal: fail closed
  if (g.slice(0, 5).every((x) => x === 0) && g[5] === 0xffff) {
    return isNonPublicIPv4(embeddedIPv4(g[6], g[7])); // ::ffff:a.b.c.d
  }
  if (g.every((x) => x === 0)) return true;                    // ::
  if (g[7] === 1 && g.slice(0, 7).every((x) => x === 0)) return true; // ::1
  if ((g[0] & 0xffc0) === 0xfe80) return true;                 // fe80::/10 link-local
  if ((g[0] & 0xfe00) === 0xfc00) return true;                 // fc00::/7 unique-local
  if ((g[0] & 0xff00) === 0xff00) return true;                 // ff00::/8 multicast
  if (g[0] === 0x0100 && g[1] === 0 && g[2] === 0 && g[3] === 0) return true; // 100::/64 discard
  if (g[0] === 0x2001 && g[1] === 0x0db8) return true;         // documentation
  if (g[0] === 0x2001 && g[1] === 0x0000) return true;         // Teredo (embeds IPv4)
  if (g[0] === 0x2001 && g[1] === 0x0002) return true;         // benchmarking
  if (g[0] === 0x2001 && ((g[1] & 0xfff0) === 0x0010 || (g[1] & 0xfff0) === 0x0020)) return true; // ORCHID
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001) return true; // local-use NAT64
  if (g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0) {
    return isNonPublicIPv4(embeddedIPv4(g[6], g[7]));          // NAT64-embedded IPv4
  }
  if (g[0] === 0x2002) return isNonPublicIPv4(embeddedIPv4(g[1], g[2])); // 6to4-embedded IPv4
  return false;
}

function isNonPublicLiteralHost(hostname) {
  const host = String(hostname || '').trim().toLowerCase().replace(/\.$/, '');
  if (!host) return true;
  if (host.includes(':')) return isNonPublicIPv6(host);
  const v4 = ipv4Octets(host);
  if (v4) return isNonPublicIPv4(v4);
  if (/^[\d.]+$/.test(host)) return true; // malformed numeric IPv4-ish literal
  if (host === 'localhost' || host.endsWith('.localhost')) return true;
  if (host === 'broadcasthost') return true;
  if (/\.(local|internal|intranet|home|lan|corp|private)$/.test(host)) return true;
  if (!host.includes('.')) return true; // single-label names are local/intranet
  return false;
}

function hasNonPublicLiteralHost(urlOrParsed) {
  const u = typeof urlOrParsed === 'string' ? parseUrl(urlOrParsed) : urlOrParsed;
  if (!u) return true;
  return isNonPublicLiteralHost(u.hostname);
}

/* Policy patterns may contain shell-style wildcards (`*`, `?`), as the
 * legacy Python policy used fnmatch. Compile them to fully anchored,
 * case-insensitive regexes with every other character escaped, so a
 * pattern can never inject regex syntax and an empty pattern matches
 * nothing. Patterns without wildcards keep their historical literal
 * behavior (substring for URLs, exact for extensions). */
function globToRegExp(pattern) {
  const p = String(pattern == null ? '' : pattern);
  if (!p) return null;
  let source = '';
  for (let i = 0; i < p.length; i++) {
    const c = p[i];
    if (c === '*') source += '.*';
    else if (c === '?') source += '.';
    else source += c.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }
  try { return new RegExp('^' + source + '$', 'i'); } catch (e) { return null; }
}

function hasGlob(pattern) {
  return /[*?]/.test(String(pattern == null ? '' : pattern));
}

function matchesGlob(value, pattern) {
  const re = globToRegExp(pattern);
  return !!(re && re.test(String(value == null ? '' : value)));
}

function isBlocked(url, pol) {
  const u = parseUrl(url);
  if (!u) return true;
  if (hasNonPublicLiteralHost(u)) return true;
  const host = u.hostname.toLowerCase();
  const sites = (pol && pol.blocked_sites) || [];
  for (const site of sites) {
    const s = hostOf(site);
    if (s && (host === s || host.endsWith('.' + s))) return true;
  }
  const urls = (pol && pol.blocked_urls) || [];
  for (const pattern of urls) {
    if (typeof pattern !== 'string' || !pattern) continue;
    if (hasGlob(pattern) ? matchesGlob(url, pattern) : url.indexOf(pattern) !== -1) return true;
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
  const list = allowed.map((a) => String(a == null ? '' : a).toLowerCase().replace(/^\./, ''));
  const found = [extensionOf(filename), extensionOf(url)].filter(Boolean);
  // Wildcard tokens (R0*, R1*, ...) match the extension case-insensitively;
  // plain tokens stay exact. An empty pattern never matches.
  return found.some((ext) => list.some((pattern) =>
    pattern && (hasGlob(pattern) ? matchesGlob(ext, pattern) : ext === pattern)));
}

/* ------------------------------------------------------------------ */
/* native messaging                                                    */
/* ------------------------------------------------------------------ */

let nativePort = null;
let nativeEnabled = true;
let nativeDisabledUntil = 0;
let nativeBackoffMs = 0;
let nextNativeId = 1;
let lastNativeError = '';
let lastNativeErrorAt = 0;
const pending = new Map();
function noteNativeError(error) {
  lastNativeError = String(error || 'native error').slice(0, 120);
  lastNativeErrorAt = Date.now();
}
const NATIVE_BACKOFF_BASE = 1000;
const NATIVE_BACKOFF_MAX = 30000;

/* The native host rejects framed JSON over 256 KiB of UTF-8 BYTES.
 * Character counts do not bound that: JSON escaping inflates control
 * characters (\u0001 -> 6 bytes) and multibyte characters cost up to
 * 4 UTF-8 bytes each. Measure the FULL serialized message before
 * posting and refuse anything over a conservative budget (margin under
 * the host limit for envelope/serialization variance). Oversized
 * messages are rejected whole, never truncated. */
const NATIVE_FRAME_LIMIT_BYTES = 256 * 1024;
const NATIVE_FRAME_BUDGET_BYTES = 200 * 1024;
const HLS_BODY_JSON_BUDGET_BYTES = 128 * 1024;
let cachedTextEncoder = null;
function utf8ByteLength(str) {
  try {
    if (!cachedTextEncoder) {
      if (typeof TextEncoder === 'undefined') throw new Error('no TextEncoder');
      cachedTextEncoder = new TextEncoder();
    }
    return cachedTextEncoder.encode(str).length;
  } catch (e) {
    // Fallback counter (exact on JSON-serialized text, whose lone
    // surrogates have already been \uXXXX-escaped by JSON.stringify).
    let n = 0;
    const s = String(str);
    for (let i = 0; i < s.length; i++) {
      const c = s.charCodeAt(i);
      if (c < 0x80) n += 1;
      else if (c < 0x800) n += 2;
      else if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length &&
               s.charCodeAt(i + 1) >= 0xdc00 && s.charCodeAt(i + 1) <= 0xdfff) { n += 4; i++; }
      else n += 3;
    }
    return n;
  }
}
function jsonUtf8ByteLength(value) {
  try { return utf8ByteLength(JSON.stringify(value)); } catch (e) { return Infinity; }
}
function exceedsNativeFrameBudget(fields) {
  return !(jsonUtf8ByteLength(fields) <= NATIVE_FRAME_BUDGET_BYTES);
}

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
      let key = id;
      let entry = pending.get(key);
      if (!entry && msg && typeof msg === 'object') {
        // The host normally echoes the messaging id. If a reply arrives with
        // a rewritten or duplicated id (for example a job id where the
        // request id should be), bind it to the oldest in-flight request whose
        // action fits the reply shape. fileInfo replies are the ones that
        // carry prompt/display markers, so they never steal another reply.
        const wanted = ('accepted_for_display' in msg || 'download_persisted' in msg ||
                        'prompt_required' in msg) ? 'fileInfo' : '';
        if (wanted) {
          for (const [pendingId, candidate] of pending) {
            if (candidate.action === wanted) { key = pendingId; entry = candidate; break; }
          }
        }
        if (!entry && pending.size === 1) {
          const only = pending.entries().next().value;
          key = only[0]; entry = only[1];
        }
      }
      if (entry) {
        pending.delete(key);
        clearTimeout(entry.timer);
        // The host echoes the messaging id on every reply. That is NOT a job
        // id; strip it so a generic {ok:true} can never be mistaken for a
        // persisted capture.
        const reply = (msg && typeof msg === 'object') ? Object.assign({}, msg) : msg;
        if (reply && reply.id === id && key === id) delete reply.id;
        entry.resolve(reply);
      }
    });
    nativePort.onDisconnect.addListener(() => {
      for (const entry of pending.values()) {
        clearTimeout(entry.timer);
        entry.resolve({ ok: false, error: 'native disconnected' });
      }
      pending.clear();
      nativePort = null;
      noteNativeError('native disconnected');
      nativeDisabledUntil = Date.now() + armNativeBackoff();
      void chrome.runtime.lastError;
    });
    return nativePort;
  } catch (e) {
    // A synchronous connect failure must not permanently disable native
    // transport: apply the same bounded backoff as a disconnect so the next
    // request can retry.
    nativeDisabledUntil = now + armNativeBackoff();
    noteNativeError('native connect failed');
    return null;
  }
}

function nativeRequest(action, fields, timeoutMs) {
  const port = connectNative();
  if (!port) return Promise.resolve({ ok: false, error: 'native unavailable' });
  const id = nextNativeId++;
  const wire = Object.assign({}, fields, { id, action });
  if (exceedsNativeFrameBudget(wire)) {
    noteNativeError('native frame too large');
    return Promise.resolve({ ok: false, error: 'native frame too large' });
  }
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      if (pending.has(id)) {
        pending.delete(id);
        noteNativeError('native timeout');
        resolve({ ok: false, error: 'native timeout' });
      }
    }, timeoutMs || 6000);
    pending.set(id, { resolve, timer, action });
    try {
      port.postMessage(wire);
    } catch (e) {
      clearTimeout(timer);
      pending.delete(id);
      noteNativeError('native send failed');
      resolve({ ok: false, error: String((e && e.message) || e) });
    }
  });
}

/* A native ack only proves a persisted job when it carries a job id and does
 * not report a display-only/pending-prompt acknowledgement. */
function provesPersistedJob(result) {
  if (!result || result.ok !== true) return false;
  if (result.download_persisted === false) return false;
  if (result.accepted_for_display === true && result.download_persisted !== true) return false;
  const id = result.taskId != null ? result.taskId
    : (result.id != null ? result.id : result.task_id);
  return id != null && String(id).trim() !== '';
}

/* ------------------------------------------------------------------ */
/* HTTP fallback                                                       */
/* ------------------------------------------------------------------ */

async function httpRequest(path, options) {
  if (NATIVE_PREVIEW) return { ok: false, error: 'Native host unavailable' };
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

// Only a scheme+host origin is retained. Paths, queries and fragments can
// carry signed tokens; the popup only needs a hostname fallback label.
function safeSummaryUrl(url) {
  try {
    const u = new URL(String(url || ''));
    if (u.protocol === 'http:' || u.protocol === 'https:') return u.origin + '/';
  } catch (e) { /* ignore */ }
  return '';
}

// Host-returned filenames bypass cleanFileName(), so reduce them to a
// bare label here: no directories, query/fragment suffix (which can carry
// signed tokens), control characters or runaway whitespace.
function safeSummaryFilename(name) {
  let s = String(name || '').split(/[\\/]/).pop() || '';
  s = s.split(/[?#]/)[0];
  return s.replace(/[\x00-\x1f\x7f]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 200);
}

function recordCapture(entry) {
  const clean = {
    url: safeSummaryUrl(entry && entry.url),
    filename: safeSummaryFilename(entry && entry.filename),
    ok: !!(entry && entry.ok),
    time: (entry && typeof entry.time === 'number' && isFinite(entry.time)) ? entry.time : Date.now()
  };
  const size = validSize(entry && entry.size);
  if (size != null) {
    clean.size = size;
    clean.sizeKind = exactKind(entry && entry.sizeKind);
  }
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

/* Privacy-safe skip reasons: only fixed codes, timestamps and NO url, header,
 * body or cookie data. Kept in a bounded ring for popup diagnostics. */
// Reason codes whitelisted by native/BROWSER_EXTENSION.md; unknown codes are
// never echoed by the popup, and no URL/header/body/cookie is ever stored.
const SKIP_REASONS = new Set([
  'MANIFEST', 'MANIFEST_UNSUPPORTED', 'STREAM_MANIFEST', 'HLS_MANIFEST',
  'DASH_MANIFEST', 'SEGMENT', 'STREAM_SEGMENT', 'HLS_SEGMENT', 'DASH_SEGMENT',
  'RANGE', 'PARTIAL', 'BLOB', 'EMPTY', 'UNSUPPORTED', 'DISABLED', 'BLOCKED',
  'NO_EVIDENCE', 'NO_OBSERVED_REQUEST', 'NOT_OBSERVED', 'UNOBSERVED',
  'NON_GET', 'HTTP_ERROR', 'TOO_LARGE', 'PRIVATE_HOST',
  'NATIVE_ERROR', 'TIMEOUT', 'INFLIGHT'
]);
function recordSkip(reason) {
  const code = SKIP_REASONS.has(reason) ? reason : 'NATIVE_ERROR';
  recentChain = recentChain.then(async () => {
    try {
      const stored = await chrome.storage.local.get({ recentSkips: [] });
      const list = Array.isArray(stored.recentSkips) ? stored.recentSkips.slice() : [];
      list.push({ reason: code, time: Date.now() });
      while (list.length > RECENT_CAP) list.shift();
      await chrome.storage.local.set({ recentSkips: list });
    } catch (e) { /* ignore */ }
  });
  return recentChain;
}

function recordCaptureResult(action, payload, result) {
  const ok = !!(result && result.ok);
  if (action === 'batch' && payload && Array.isArray(payload.items)) {
    const detailed = (result && Array.isArray(result.results) &&
                      result.results.length === payload.items.length) ? result.results : null;
    // Unindexed batch replies are handled by per-item enqueue, which records
    // each item itself; don't duplicate those entries here.
    if (!detailed) return;
    payload.items.slice(0, RECENT_CAP).forEach((item, i) => {
      const r = detailed[i];
      recordCapture({
        url: (item && item.url) || '',
        filename: (r && r.filename) || (item && item.filename) || '',
        ok: r ? !!r.ok : ok,
        size: (item && (item.fileSize != null ? item.fileSize : item.size)),
        sizeKind: item && item.sizeKind
      });
    });
    return;
  }
  if (action === 'enqueue' || action === 'media') {
    if (!payload) return;
    recordCapture({
      url: payload.url || '',
      filename: (result && result.filename) || payload.filename || '',
      ok,
      size: payload.fileSize,
      sizeKind: payload.sizeKind
    });
  }
}

// Probes carry a urls[] array rather than a url, so keying on payload.url
// collapsed every concurrent probe into one in-flight request. Key on the
// actual request contents instead; fileInfo/showFileInfo are always one-off.
function stableKey(action, payload) {
  const p = payload || {};
  if (action === 'probe') {
    return 'probe:' + JSON.stringify(p.urls || []) + '|' + JSON.stringify(p.evidence || null);
  }
  // Deterministic captureIds already key fileInfo/manual requests; the
  // fallback keeps a payload without one from collapsing concurrent calls.
  if (action === 'fileInfo') return 'fileInfo:' + String(p.captureId || p.url || '');
  return String(p.url || p.manifestUrl || '');
}

function postToApp(action, payload, options) {
  const opts = options || {};
  const captureId = payload && payload.captureId;
  const key = opts.key || (captureId ? ('cap:' + captureId) :
    ('act:' + action + ':' + stableKey(action, payload)));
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
    } else if (opts.nativeOnly) {
      // Never substitute HTTP or unobserved metadata for a native failure.
      activeTransport = 'none';
      noteNativeError((nativeResult && nativeResult.error) || 'native failed');
      result = nativeResult || { ok: false, error: 'native unavailable' };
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
    // Packaged native path: a generic ok for enqueue does not prove a
    // durable job was persisted. Normalise it to a failure here so the
    // capture ring, manual/bulk callers and notifications can never
    // render or count it as "added". Legacy (non-packaged) replies keep
    // their historical ok semantics.
    if (NATIVE_PREVIEW && action === 'enqueue' && result && result.ok &&
        !provesPersistedJob(result)) {
      result = { ok: false, error: 'native host did not confirm a persisted job' };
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

/* Deterministic idempotency key for explicit UI requests (File Info, manual
 * Download). The same tab + durable URL always maps to the same captureId, so
 * a double click, overlapping triggers (play icon + label), or a retried
 * message dedupes on both the worker and the native host instead of opening
 * a second prompt or row. */
function fnv1a(text, seed) {
  let h = seed >>> 0;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619) >>> 0;
  }
  return h >>> 0;
}
function captureIdFor(kind, tabId, url) {
  const key = String(tabId == null ? -1 : tabId) + '|' + String(url || '');
  const a = fnv1a(key, 2166136261);
  const b = fnv1a(key, 973133709);
  return 'mydm-' + kind + '-' + a.toString(36) + b.toString(36);
}

/* Size handoff. Chrome reports -1 when it does not know a size; manifests and
 * range headers are exact, caller-provided values are only hints unless the
 * caller explicitly marks them exact. Invalid/negative sizes are rejected. */
function validSize(value) {
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) value = Number(value);
  if (typeof value !== 'number' || !isFinite(value) || value <= 0) return null;
  return Math.floor(value);
}

const SIZE_KINDS = ['EXACT', 'AVERAGE', 'PEAK', 'UNKNOWN'];
function sizeKindOf(value) {
  const k = String(value || '').trim().toUpperCase();
  return SIZE_KINDS.indexOf(k) >= 0 ? k : '';
}
// Only an explicit EXACT is treated as exact; every other/absent hint stays
// UNKNOWN. AVERAGE/PEAK are preserved as estimates, never upgraded.
function exactKind(kind) {
  return sizeKindOf(kind) || 'UNKNOWN';
}

function sizeFromRange(value) {
  // Strict "bytes start-end/total": end must cover start and the total
  // must cover the range (total >= end+1); "*" totals prove nothing.
  const m = /^bytes\s+(\d+)\s*-\s*(\d+)\s*\/\s*(\d+|\*)$/i.exec(String(value || '').trim());
  if (!m || m[3] === '*') return null;
  const start = Number(m[1]), end = Number(m[2]), total = Number(m[3]);
  if (!isFinite(start) || !isFinite(end) || !(total >= end + 1) || end < start) return null;
  return validSize(total);
}

function sizeFromHeaders(headers, status, url) {
  // Header names are case-insensitive; observed headers may preserve any
  // casing from the browser, so normalise keys before lookup.
  const h = {};
  for (const key of Object.keys(headers || {})) h[key.toLowerCase()] = headers[key];
  // A media/manifest URL answered with an HTML/JSON/plain-text body is a
  // soft error page; its tiny Content-Length is never a media file size.
  const contentType = String(h['content-type'] || '');
  if (url && contentType && typeof MyDMClassify !== 'undefined' && MyDMClassify &&
      MyDMClassify.isDocumentMime(contentType) &&
      (MyDMClassify.hasMediaExt(url) || MyDMClassify.isManifestUrl(url))) return null;
  const ranged = sizeFromRange(h['content-range'] || '');
  if (ranged != null) return { size: ranged, sizeKind: 'EXACT' };
  // A 206 without a valid Content-Range total carries only a partial
  // byte count in Content-Length; never present it as the file size.
  if (status === 206) return null;
  // A compressed Content-Length is the wire size, not the decoded file
  // size. Do not mark it EXACT here; pickSize() can still prefer a
  // reliable browser-reported totalBytes/fileSize when one exists.
  const encoding = String(h['content-encoding'] || '').trim().toLowerCase();
  if (encoding && encoding !== 'identity') return null;
  const size = validSize(h['content-length'] || '');
  if (size != null) return { size, sizeKind: 'EXACT' };
  return null;
}

function pickSize(auto, headerSize, hintSize, hintKind) {
  let autoSize = auto ? validSize(auto.totalBytes) : null;
  if (autoSize == null && auto) autoSize = validSize(auto.fileSize);
  if (autoSize != null) return { size: autoSize, sizeKind: 'EXACT' };
  if (headerSize && headerSize.size != null) return headerSize;
  const hint = validSize(hintSize);
  if (hint != null) return { size: hint, sizeKind: exactKind(hintKind) };
  return null;
}

function cleanFileName(name) {
  // '|' is the usual page-title separator ("Title | Site"); turn it into
  // '-' so a title-derived name keeps the title's own punctuation instead
  // of acquiring a stray underscore.
  return String(name || '')
    .replace(/\|/g, '-')
    .replace(/[<>:"\\?*\x00-\x1f]/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 140);
}

// Case-insensitive response-header lookup on a plain header object.
function headerValue(headers, name) {
  const wanted = String(name || '').toLowerCase();
  for (const key of Object.keys(headers || {})) {
    if (String(key).toLowerCase() === wanted) return String(headers[key] == null ? '' : headers[key]);
  }
  return '';
}

// Filename from a Content-Disposition header: RFC 5987 filename* first, then
// the plain (quoted or bare) filename parameter. Never returns a path.
// Must not regress on `attachment; filename=""; filename*=UTF-8''` (bunkr's
// CDN): that header yields '', never the charset token `UTF-8`.
function dispositionFilename(value) {
  const text = String(value || '');
  if (!text) return '';
  const star = /filename\*\s*=\s*([^;]+)/i.exec(text);
  if (star) {
    let raw = star[1].trim();
    // Only the parameter itself is unwrapped; the encoded value is not.
    if (raw.length >= 2 && raw[0] === '"' && raw[raw.length - 1] === '"') {
      raw = raw.slice(1, -1);
    }
    const parts = raw.split("'");
    if (parts.length >= 3) {
      const charset = parts[0].trim().toLowerCase();
      const encoded = parts.slice(2).join("'");
      const known = charset === 'utf-8' || charset === 'utf8' ||
        charset === 'iso-8859-1' || charset === 'latin-1' || charset === 'us-ascii';
      if (known) {
        let decoded = null;
        try {
          if (charset === 'iso-8859-1' || charset === 'latin-1') {
            // Each %XX is one byte and one code point; reject broken escapes.
            if (!/%(?![0-9A-Fa-f]{2})/.test(encoded)) {
              decoded = encoded.replace(/%([0-9A-Fa-f]{2})/g,
                (_, h) => String.fromCharCode(parseInt(h, 16)));
            }
          } else {
            decoded = decodeURIComponent(encoded);
          }
        } catch (e) { decoded = null; /* invalid UTF-8/escape: treat as absent */ }
        if (decoded && charset === 'us-ascii' && /[^\x00-\x7f]/.test(decoded)) decoded = null;
        if (decoded) return decoded;
      }
    }
  }
  const plain = /filename\s*=\s*("((?:\\.|[^"\\])*)"|[^;]+)/i.exec(text);
  if (!plain) return '';
  const name = plain[2] != null ? plain[2].replace(/\\(.)/g, '$1') : plain[1].trim();
  return name;
}

// A server-minted opaque stem carries no human name: a generic script
// endpoint ("remote_control", "get_file", ...), a long hex digest, or a long
// unbroken token is a storage key, not a title. Mirrors opaque_stem() in
// native/link_parity.h.
function isOpaqueFilename(name) {
  const text = String(name || '');
  if (!text) return false;
  const dot = text.lastIndexOf('.');
  const stem = dot >= 0 ? text.slice(0, dot) : text;
  const lower = stem.toLowerCase();
  if (lower === 'remote_control' || lower === 'get_file' ||
      lower === 'download' || lower === 'index' || lower === 'default') {
    return true;
  }
  if (stem.length < 32) return false;
  let hex = true;
  let token = true;
  for (const c of stem) {
    hex = hex && /[0-9a-fA-F]/.test(c);
    token = token && /[0-9A-Za-z_-]/.test(c);
  }
  return hex || (token && stem.length >= 64);
}

// One filename precedence for every capture path: explicit name (observed
// Content-Disposition / candidate name) > observed Content-Disposition.
// Only trustworthy human names leave the worker; everything else returns ''
// so the native host's resolver (CD > original URL > file= query > page
// title + MIME > final URL) can pick a proper name.
function pickCaptureFilename(options) {
  const opts = options || {};
  const explicit = cleanFileName(opts.explicit || '');
  if (explicit && explicit !== '.' && explicit !== '..' && !isOpaqueFilename(explicit)) {
    return explicit;
  }
  const cd = cleanFileName(dispositionFilename(headerValue(opts.headers || {}, 'content-disposition')));
  if (cd && cd !== '.' && cd !== '..' && !isOpaqueFilename(cd)) return cd;
  return '';
}

// --- media filename derivation -------------------------------------------
// Saved extension video/audio captures prefer the human tab title plus the
// media's real extension over an opaque server filename. A generic or missing
// title falls back to the existing server/explicit name rules in
// pickCaptureFilename. Bulk/"Add all detected media" and browser-download
// takeover deliberately keep their source names and do not call this.
const MEDIA_TITLE_EXT = /\.(?:mp4|m4v|webm|mkv|mov|avi|flv|ts|mp3|m4a|aac|wav|ogg|opus|flac|m3u8|mpd)$/i;
const MEDIA_URL_EXT = /\.(m3u8|mpd|mp4|m4v|webm|mkv|mov|avi|flv|ts|mp3|m4a|aac|wav|ogg|opus|flac)(?=$|[&#/?\s])/i;
const MEDIA_EXT_BY_MIME = {
  'video/mp4': 'mp4',
  'video/webm': 'webm',
  'video/x-matroska': 'mkv',
  'video/quicktime': 'mov',
  'video/x-msvideo': 'avi',
  'video/x-flv': 'flv',
  'video/x-m4v': 'm4v',
  'video/mp2t': 'ts',
  'audio/flac': 'flac',
  'audio/x-flac': 'flac',
  'audio/mpeg': 'mp3',
  'audio/mp3': 'mp3',
  'audio/mp4': 'm4a',
  'audio/x-m4a': 'm4a',
  'audio/m4a': 'm4a',
  'audio/aac': 'aac',
  'audio/wav': 'wav',
  'audio/x-wav': 'wav',
  'audio/ogg': 'ogg',
  'audio/opus': 'opus'
};

function mediaExtensionForSource(url, mime, body) {
  const text = String(mime || '').toLowerCase();
  const base = text.split(';')[0].trim();
  const kind = typeof manifestKind === 'function' ? manifestKind(body || '') : '';
  if (kind === 'hls') return 'm3u8';
  if (kind === 'dash') return 'mpd';
  if (/dash\+xml/.test(base)) return 'mpd';
  if (/mpegurl/.test(base)) return 'm3u8';
  if (Object.prototype.hasOwnProperty.call(MEDIA_EXT_BY_MIME, base)) {
    return MEDIA_EXT_BY_MIME[base];
  }
  if (/^(?:video|audio)\//.test(base)) {
    const sub = base.slice(base.indexOf('/') + 1);
    if (/^(?:mp4|m4v|webm|mkv|mov|avi|flv|ts|mp3|m4a|aac|wav|ogg|opus|flac)$/.test(sub)) return sub;
  }
  let decoded = String(url || '');
  try { decoded = decodeURIComponent(decoded); } catch (e) { /* keep raw */ }
  const m = MEDIA_URL_EXT.exec(decoded);
  return m ? m[1].toLowerCase() : '';
}

// Referrers and request initiators are usually cut down to the bare origin, so
// take the first address that still has a path or query.
function fullPageUrl(...addresses) {
  let origin = '';
  for (const address of addresses) {
    const u = parseUrl(address || '');
    if (!u || !/^https?:$/.test(u.protocol)) continue;
    if (u.pathname !== '/' || u.search) return u.href;
    origin = origin || u.href;
  }
  return origin;
}

function isGenericMediaTitle(title) {
  const text = cleanFileName(title).replace(/[.\s]+$/, '').trim();
  const lower = text.toLowerCase();
  if (!lower) return true;
  if (/^(?:untitled|video|audio|media|video player|media player|player|stream|streaming|download|downloads|page|watch|index|default|file|new tab|loading|captured stream|unknown|home|web page|auto|hd|sd|\d{3,4}p?|\d+x\d+)$/.test(lower)) {
    return true;
  }
  // A URL/domain is a page location, not a human media title.
  if (/^(?:https?:\/\/|www\.)/.test(lower)) return true;
  if (/^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::\d+)?(?:\/.*)?$/.test(lower)) return true;
  return false;
}

function mediaCaptureFilename(options) {
  const opts = options || {};
  const headers = opts.headers || {};
  const mime = opts.mime || headerValue(headers, 'content-type') || '';
  const fallback = pickCaptureFilename(opts);
  const ext = mediaExtensionForSource(opts.url || '', mime, opts.body || '');
  if (!ext) return fallback;
  const title = opts.title || '';
  if (isGenericMediaTitle(title)) return fallback;
  let stem = cleanFileName(String(title).replace(/^\(\d+\)\s*/, ''))
    .replace(MEDIA_TITLE_EXT, '').trim();
  if (!stem || stem === '.' || stem === '..' || isOpaqueFilename(stem)) return fallback;
  const suffix = '.' + ext;
  const maxStem = Math.max(1, 140 - suffix.length);
  if (stem.length > maxStem) stem = stem.slice(0, maxStem).trim();
  return stem ? stem + suffix : fallback;
}

function buildCapture(o) {
  // Never replay a captured partial Range (bytes=N-); the native transfer
  // generates its own ranges. Guard here as well as in the watcher/native.
  const requestHeaders = {};
  for (const key of Object.keys(o.requestHeaders || {})) {
    const lower = key.toLowerCase();
    if (lower === 'range' || lower === 'if-range') continue;
    requestHeaders[key] = o.requestHeaders[key];
  }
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
    status: (typeof o.status === 'number') ? o.status : undefined,
    resourceType: o.resourceType || '',
    requestHeaders: requestHeaders,
    responseHeaders: o.responseHeaders || {},
    // Origin-leg evidence (bound natively to the durable URL). Optional so
    // old clients/rows are unaffected.
    ...(o.originRequestHeaders ? { originRequestHeaders: o.originRequestHeaders } : {}),
    ...(o.originCookies !== undefined ? { originCookies: o.originCookies } : {}),
    cookies: o.cookies || undefined,
    observed: !!o.observed,
    manual: !!o.manual
  };
  const sized = validSize(o.fileSize);
  if (sized != null) {
    dto.fileSize = sized;
    dto.sizeKind = exactKind(o.sizeKind);
  }
  if (o.finalUrl) dto.finalUrl = o.finalUrl; // signed-link hint, never the job URL
  if (o.manifestBody) dto.manifestBody = o.manifestBody;
  if (o.frameUrl) dto.frameUrl = o.frameUrl;
  if (typeof o.frameId === 'number') dto.frameId = o.frameId;
  if (o.manifestUrl) dto.manifestUrl = o.manifestUrl;
  if (typeof o.segmentCount === 'number') dto.segmentCount = o.segmentCount;
  return dto;
}

// A manifest cannot go through `enqueue` (native rejects it). Route it to the
// media action instead, which keeps the same captureId and job persistence.
function isManifestCapture(dto) {
  if (!dto) return false;
  if (dto.manifestBody) return true;
  const mime = String(dto.mimeType || '');
  const url = dto.url || dto.originalUrl || dto.finalUrl || '';
  if (typeof MyDMClassify !== 'undefined' && MyDMClassify) {
    return MyDMClassify.isManifestUrl(url) || MyDMClassify.isManifestMime(mime);
  }
  if (/mpegurl|dash\+xml/i.test(mime)) return true;
  try {
    const u = new URL(url);
    return /\.(m3u8|mpd)\/?$/i.test(u.pathname);
  } catch (e) { return false; }
}
function enqueueActionFor(dto) { return isManifestCapture(dto) ? 'media' : 'enqueue'; }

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

/* Real observed evidence for a URL, when the watcher recorded the browser's
 * own request for it (the durable pre-redirect URL and the signed final URL
 * resolve to the same record). Manual and File Info paths previously sent
 * fabricated headers only, so the desktop app could not replay the request
 * the browser actually made: no signed-link hint, no origin-leg evidence,
 * no Content-Disposition and often no size. */
function observedEvidence(url) {
  const rec = (typeof RequestWatcher !== 'undefined' &&
               typeof RequestWatcher.find === 'function')
    ? RequestWatcher.find(url) : null;
  if (!rec) return null;
  const sized = sizeFromHeaders(rec.responseHeaders || {}, rec.status, rec.url || url);
  const ctype = rec.responseHeaders &&
    (rec.responseHeaders['content-type'] || rec.responseHeaders['Content-Type']);
  return {
    finalUrl: rec.url || '',
    originUrl: rec.originUrl || '',
    requestHeaders: rec.requestHeaders || {},
    originRequestHeaders: rec.originRequestHeaders || {},
    originCookies: rec.originCookies,
    responseHeaders: rec.responseHeaders || {},
    filename: dispositionFilename(headerValue(rec.responseHeaders || {}, 'content-disposition')),
    cookies: rec.cookies,
    status: rec.status,
    mimeType: ctype || '',
    size: sized ? sized.size : undefined,
    sizeKind: sized ? sized.sizeKind : undefined
  };
}

/* Split a user-supplied URL into (durable, signed hint) using observed
 * evidence: the signed final URL the browser was redirected to must never
 * become the persisted job URL when its durable origin is known. */
function durableSplit(u, ev) {
  if (ev && ev.originUrl && ev.originUrl !== u.href && u.href === ev.finalUrl) {
    return { url: ev.originUrl, finalUrl: u.href };
  }
  return { url: u.href, finalUrl: (ev && ev.finalUrl && ev.finalUrl !== u.href)
    ? ev.finalUrl : '' };
}

/* Explicit enqueue (context menu, popup, content script, bulk). Observed
 * evidence is attached when the watcher has it; otherwise the request is
 * manual/unobserved as before. */
async function enqueueManual(options) {
  const u = parseUrl(options.url);
  if (!u) return { ok: false, error: 'unsupported URL' };
  if (hasNonPublicLiteralHost(u)) return { ok: false, error: 'blocked non-public host' };
  const ref = options.referer || options.pageUrl || options.tabUrl || '';
  const ctx = await tabContext(options.tabId, ref);
  const ev = observedEvidence(u.href);
  const split = durableSplit(u, ev);
  let filename;
  if (options.useTitle) {
    const tabTitle = (!isGenericMediaTitle(ctx.tabTitle) && ctx.tabTitle)
      ? ctx.tabTitle
      : (options.tabTitle || ctx.tabTitle || options.title || '');
    filename = mediaCaptureFilename({
      explicit: options.filename || '',
      headers: ev ? ev.responseHeaders : {},
      url: split.url || u.href,
      title: tabTitle,
      mime: options.mime || (ev && ev.mimeType) || '',
      body: options.manifestBody || options.body || ''
    });
  } else {
    // Right-click/link downloads keep the pre-existing source-name logic and
    // never substitute the tab title for the server/URL name.
    filename = pickCaptureFilename({
      explicit: options.filename || '',
      headers: ev ? ev.responseHeaders : {},
      url: split.url,
      title: options.title || '',
      mime: options.mime || (ev && ev.mimeType) || ''
    });
  }
  const senderTabId = (typeof options.tabId === 'number' && options.tabId >= 0)
    ? options.tabId : -1;
  const evSize = validSize(options.fileSize);
  const dto = buildCapture({
    captureId: captureIdFor('manual', senderTabId, split.url),
    method: (ev && ev.status) ? 'GET' : 'GET',
    url: split.url,
    originalUrl: (ev && ev.originUrl && ev.originUrl !== split.url) ? ev.originUrl : '',
    finalUrl: split.finalUrl || undefined,
    sourceUrl: fullPageUrl(ctx.tabUrl, options.pageUrl, ref) ||
      ctx.tabUrl || options.pageUrl || ref || split.url,
    referer: options.frameUrl || ref,
    tabUrl: ctx.tabUrl || ref,
    tabTitle: ctx.tabTitle || options.tabTitle || '',
    frameUrl: options.frameUrl || '',
    filename,
    mimeType: options.mime || (ev && ev.mimeType) || '',
    fileSize: evSize != null ? options.fileSize : (ev ? ev.size : options.fileSize),
    sizeKind: evSize != null ? options.sizeKind : (ev ? ev.sizeKind : options.sizeKind),
    status: ev ? ev.status : undefined,
    requestHeaders: ev ? ev.requestHeaders : manualHeaders(options.frameUrl || ref),
    originRequestHeaders: ev ? ev.originRequestHeaders : undefined,
    originCookies: ev ? ev.originCookies : undefined,
    responseHeaders: ev ? ev.responseHeaders : {},
    cookies: (ev && ev.cookies) || await cookieHeader(split.url),
    observed: !!ev,
    manual: !ev
  });
  const result = await postToApp('enqueue', dto);
  return result;
}

// Bounded single-flight: startup, appUrl changes, popup status and a cold
// download event can all ask for a sync at once. In the packaged worker the
// sync is native-only, so "connected" always means the native host answered
// (never a HTTP guess); legacy repo builds fall back to HTTP (see below).
let syncInFlight = null;
function syncWithApp() {
  if (syncInFlight) return syncInFlight;
  syncInFlight = (async () => {
    await loadPolicy();
    const native = await nativeRequest('sync', { action: 'sync' }, 2500);
    if (native && native.ok) {
      activeTransport = 'native';
      lastNativeError = '';
      await savePolicy(native);
      return true;
    }
    noteNativeError((native && native.error) || 'native sync failed');
    // Legacy repo builds (non-packaged) keep their HTTP fallback when no
    // native host answers. The packaged worker is native-only: httpSync
    // is never attempted there (httpRequest refuses it outright as a
    // second guard), so packaged "connected" stays host-proven only.
    if (!NATIVE_PREVIEW) {
      const synced = await httpSync();
      if (synced && synced.ok !== false) {
        activeTransport = 'http';
        await savePolicy(synced);
        return true;
      }
    }
    activeTransport = 'none';
    markDisconnected();
    return false;
  })();
  const clear = () => { syncInFlight = null; };
  syncInFlight.then(clear, clear);
  return syncInFlight;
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
      const url = download.finalUrl || download.url;
      if (!parseUrl(url)) { recordSkip('UNSUPPORTED'); return; }
      // Look up the observed request concurrently with the policy/sync wait:
      // a cold worker used to serialize the evidence grace behind the native
      // sync round-trip before anything could be enqueued.
      const evidencePromise = Promise.resolve(RequestWatcher.findEventually(url)).then(
        (hit) => hit || RequestWatcher.find(download.url));
      // Cold-worker race: this event can fire before initialize()'s sync
      // has replied, leaving pol.connected=false even though the host is
      // fine. Honour an explicit user/policy opt-out first (no network),
      // then join/start the bounded single-flight sync and re-read policy.
      const userEnabled = (await chrome.storage.local.get({ captureDownloads: true })).captureDownloads;
      if (!userEnabled) { recordSkip('DISABLED'); return; }
      let pol = await getPolicy();
      if (pol.enabled === false) { recordSkip('DISABLED'); return; }
      if (!pol.connected) {
        await syncWithApp();
        pol = await getPolicy();
      }
      if (!pol.enabled || !pol.connected) { recordSkip('DISABLED'); return; }
      if (isBlocked(url, pol)) { recordSkip('BLOCKED'); return; }

      // Require real observed 2xx GET evidence; never fall back to bare
      // download metadata. A short bounded correlation grace covers header
      // timing without ever blocking the browser download.
      const candidate = await evidencePromise;
      if (!candidate || candidate.status < 200 || candidate.status >= 300 ||
          (candidate.method || 'GET').toUpperCase() !== 'GET') {
        recordSkip('NO_EVIDENCE');
        return;
      }
      // A media/manifest URL answered with an HTML/JSON/text body is a soft
      // error page (expired signed link, login stub). Taking it over would
      // persist a tiny "37-byte" copy; leave it to the browser instead.
      if (typeof MyDMClassify !== 'undefined' && MyDMClassify) {
        const observedType = headerValue(candidate.responseHeaders || {}, 'content-type');
        const mediaLike = MyDMClassify.hasMediaExt(url) || MyDMClassify.isManifestUrl(url) ||
          MyDMClassify.hasMediaExt(candidate.url || '') || MyDMClassify.isManifestUrl(candidate.url || '');
        if (mediaLike && MyDMClassify.isDocumentMime(observedType)) {
          recordSkip('HTTP_ERROR');
          return;
        }
      }
      // Defence in depth (the download URL is checked above): the observed
      // candidate URL itself must be a public literal, e.g. after a
      // redirect chain. The browser download is left untouched either way.
      if (hasNonPublicLiteralHost(candidate.url || url)) {
        recordSkip('BLOCKED');
        return;
      }

      // Chrome's settled name already honours Content-Disposition; keep a
      // header/URL fallback for the rare event that carries no filename.
      const filename = cleanFileName(
        (download.filename || '').split(/[\\/]/).pop() || '') ||
        pickCaptureFilename({
          headers: candidate.responseHeaders || {},
          url: candidate.url || url,
          title: '',
          mime: download.mime || ''
        });
      if (!allowedByExtension(filename, url, pol.allowed_extensions)) {
        recordSkip('BLOCKED');
        return;
      }

      const frameUrl = candidate.frameUrl || '';
      const ctx = await tabContext(candidate.tabId,
        frameUrl || download.referrer || candidate.initiator);
      const sizeInfo = pickSize(download,
        sizeFromHeaders(candidate.responseHeaders, candidate.status, candidate.url || url), null, null);
      const dto = buildCapture({
        captureId: newCaptureId(),
        method: candidate.method || 'GET',
        url: candidate.url || url,
        originalUrl: (candidate.originUrl && candidate.originUrl !== url) ? candidate.originUrl : '',
        // Save the tab's full page address (what Refresh Address re-reads),
        // never the bare request origin from initiator.
        sourceUrl: fullPageUrl(ctx.tabUrl, frameUrl, download.referrer,
          candidate.initiator),
        referer: frameUrl || download.referrer || (candidate.requestHeaders && candidate.requestHeaders.Referer) || '',
        tabUrl: ctx.tabUrl || download.referrer || '',
        tabTitle: ctx.tabTitle || '',
        frameUrl,
        frameId: candidate.frameId,
        filename,
        mimeType: download.mime || '',
        fileSize: sizeInfo ? sizeInfo.size : undefined,
        sizeKind: sizeInfo ? sizeInfo.sizeKind : undefined,
        status: candidate.status,
        resourceType: candidate.resourceType,
        requestHeaders: candidate.requestHeaders || {},
        originRequestHeaders: candidate.originRequestHeaders || {},
        originCookies: candidate.originCookies,
        responseHeaders: candidate.responseHeaders || {},
        cookies: candidate.cookies,
        observed: true,
        manual: false
      });

      // Native-only handoff. Cancellation requires a reply that proves the job
      // was persisted (job id present, not a display-only/pending prompt).
      // HTTP fallback and unobserved metadata are never used here; on timeout
      // or failure the browser download is left completely alone.
      const captureAction = enqueueActionFor(dto);
      const ack = await nativeRequest(captureAction,
        Object.assign({}, dto, { action: captureAction }), 6000);
      if (!provesPersistedJob(ack)) {
        recordSkip(ack && ack.error === 'native timeout' ? 'TIMEOUT' : 'NATIVE_ERROR');
        return;
      }
      recordCapture({ url: dto.url, filename: dto.filename, ok: true,
                      size: sizeInfo ? sizeInfo.size : undefined,
                      sizeKind: sizeInfo ? sizeInfo.sizeKind : undefined });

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
      } finally {
        if (shelfHidden) await setDownloadsShelf(true);
      }
    } catch (e) { /* never interfere with the browser download */ }
  })();
});

/* ------------------------------------------------------------------ */
/* passive media detection                                             */
/* ------------------------------------------------------------------ */

// Classification (media/manifest extensions, MIME types, stream-hint URL
// patterns, segment and noise lists) comes from the shared classify.js
// module, configured by the desktop policy snapshot. This wrapper keeps the
// existing call sites and test seams.
function viableMedia(url, contentType) {
  if (typeof MyDMClassify === 'undefined' || !MyDMClassify) return false;
  return MyDMClassify.isViableMedia(url, contentType);
}

const mediaSeen = new Map();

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
  const manifestType = MyDMClassify.isManifestMime(contentType);
  if (MyDMClassify.isManifestUrl(url) || manifestType) {
    entry = { manifestUrl: url, segments: new Set(), time: now };
    mediaPairs.set(tabId, entry);
  } else if (entry && MyDMClassify.isSegment(url)) {
    if (entry.segments.size < 500) entry.segments.add(url.split(/[?#]/)[0]);
    entry.time = now;
  }
  return entry;
}

/* IDM-style active-stream capture list, per tab.
 *
 * The content script reports the actively playing media element and its
 * currentSrc.  Only streams that belong to that same file enter the list: a
 * quality/source switch keeps the earlier qualities of the file and adds the
 * newly selected stream (deduped by URL + quality), while unrelated
 * background/ad media is ignored.  Navigation resets the tab's list.
 * Entries hold only http(s) URLs already observed by the worker. */
const CAPTURE_LIST_CAP = 40;
const activeMediaByTab = new Map(); // tabId -> { elementKey, url, fileKey, time }
const captureListByTab = new Map(); // tabId -> { fileKey, seen: Set, entries: [], time }

function mediaQuality(url) {
  let path = String(url || '');
  try {
    const u = new URL(path);
    path = u.pathname;
  } catch (e) { /* keep the raw text */ }
  let m = /(?:^|[^0-9])(\d{3,4})p(?:[^0-9]|$)/i.exec(path);
  if (m) return m[1] + 'p';
  m = /(?:^|[^0-9])(\d{3,4})x(\d{3,4})(?:[^0-9]|$)/.exec(path);
  return m ? m[2] + 'p' : '';
}

// A file key ignores quality tokens and the media extension, so 480p/720p
// variants of one movie compare equal while two different files in the same
// CDN directory do not.
function mediaFileKey(url) {
  try {
    const u = new URL(String(url || ''));
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return '';
    const QUALITY = /(?:\d{3,4}p|\d{3,4}x\d{3,4}|\d{3,4}kbps)/gi;
    const path = u.pathname.replace(/\/+$/, '');
    const slash = path.lastIndexOf('/');
    // Keep the quality-stripped file stem too: a CDN directory can host many
    // unrelated files (file-host /storage/media), so directory alone would
    // merge every video on the site into one capture list.
    const rawDir = slash >= 0 ? path.slice(0, slash) : '';
    const rawName = slash >= 0 ? path.slice(slash + 1) : path;
    const dir = rawDir.replace(QUALITY, '').replace(/\/+/g, '/').replace(/\/+$/, '');
    const stem = rawName.replace(QUALITY, '').replace(/\.[a-z0-9]{1,5}$/i, '');
    return u.origin + dir + '|' + stem;
  } catch (e) { return ''; }
}

function resetCaptureList(tabId) {
  activeMediaByTab.delete(tabId);
  captureListByTab.delete(tabId);
}

function activeMediaFor(tabId) {
  // Kept until navigation, a tab close or an explicit reset: a paused video
  // is still the active file and must not lose its captured qualities.
  return activeMediaByTab.get(tabId) || null;
}

// Keep `seen` exactly in step with `entries`: eviction drops only the removed
// entry's dedupe key, never every quality sharing the same URL.
function evictCaptureEntries(list) {
  while (list.entries.length > CAPTURE_LIST_CAP) list.entries.shift();
  const seen = new Set();
  for (const entry of list.entries) seen.add(entry.url + '|' + entry.quality);
  list.seen = seen;
}

function offerCapture(tabId, url, meta) {
  if (typeof tabId !== 'number' || tabId < 0) return null;
  const active = activeMediaFor(tabId);
  if (!active) return null; // no active video: legacy detection stays in charge
  const u = parseUrl(url);
  if (!u) return null;
  const fileKey = mediaFileKey(u.href);
  if (active.fileKey && fileKey && active.fileKey !== fileKey) return null; // unrelated
  if (!active.fileKey && fileKey) active.fileKey = fileKey;
  const quality = mediaQuality(u.href);
  const dedupe = u.href + '|' + quality;
  let list = captureListByTab.get(tabId);
  if (!list) {
    list = { fileKey: active.fileKey || fileKey || '', seen: new Set(), entries: [], time: Date.now() };
    captureListByTab.set(tabId, list);
  }
  if (!list.fileKey && (active.fileKey || fileKey)) list.fileKey = active.fileKey || fileKey;
  if (list.seen.has(dedupe)) return null;
  // A new signed address for an already listed quality replaces the old
  // (possibly expired) one instead of piling up stale variants.  Other
  // qualities of the same file stay in the list.
  const family = list.fileKey || fileKey;
  if (family) {
    list.entries = list.entries.filter(
      (entry) => !(entry.quality === quality && mediaFileKey(entry.url) === family));
  }
  list.entries.push({
    url: u.href,
    quality,
    label: quality || (meta && meta.label) || '',
    filename: u.pathname.split('/').pop() || '',
    time: Date.now()
  });
  evictCaptureEntries(list);
  list.time = Date.now();
  return list.entries[list.entries.length - 1];
}

function setActiveMedia(tabId, message) {
  if (typeof tabId !== 'number' || tabId < 0) return null;
  if (!message || message.reset || !message.url) {
    resetCaptureList(tabId);
    return null;
  }
  const fileKey = mediaFileKey(message.url);
  const elementKey = String(message.elementKey || '');
  const prev = activeMediaByTab.get(tabId);
  // Same element and same file family (or an unknown/blob source) means a
  // quality switch: keep the file's earlier qualities. A different element or
  // media directory is a different file and starts a fresh list.
  const sameFile = !!prev &&
    prev.elementKey === elementKey &&
    (!prev.fileKey || !fileKey || prev.fileKey === fileKey);
  activeMediaByTab.set(tabId, {
    elementKey,
    url: message.url,
    fileKey,
    time: Date.now()
  });
  let list = captureListByTab.get(tabId);
  if (!list || !sameFile) {
    // A different file: the previous file's qualities are no longer relevant.
    list = { fileKey: fileKey || (prev && prev.fileKey) || '', seen: new Set(), entries: [], time: Date.now() };
    captureListByTab.set(tabId, list);
  }
  const active = activeMediaByTab.get(tabId);
  if (!list.fileKey && fileKey) list.fileKey = fileKey;
  if (!active.fileKey && list.fileKey) active.fileKey = list.fileKey;
  // The selected source itself is a stream of the active file.
  offerCapture(tabId, message.url, { source: 'currentSrc' });
  return active;
}

function captureListFor(tabId) {
  const list = captureListByTab.get(tabId);
  return list ? list.entries.slice() : [];
}

try {
  if (chrome.tabs && chrome.tabs.onUpdated) {
    chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
      if (!changeInfo) return;
      // SPA navigations report a new URL; a real load reports 'loading'.
      if (changeInfo.status === 'loading' || typeof changeInfo.url === 'string') {
        resetCaptureList(tabId);
      }
    });
  }
  if (chrome.tabs && chrome.tabs.onRemoved) {
    chrome.tabs.onRemoved.addListener((tabId) => resetCaptureList(tabId));
  }
} catch (e) { /* tabs API unavailable */ }
try {
  if (chrome.webNavigation && chrome.webNavigation.onCommitted) {
    chrome.webNavigation.onCommitted.addListener((details) => {
      if (details && details.frameId === 0) resetCaptureList(details.tabId);
    });
  }
} catch (e) { /* webNavigation unavailable */ }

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
        const hdrs = {};
        for (const r of (details.responseHeaders || [])) {
          if (r && r.name) hdrs[String(r.name).toLowerCase()] = String(r.value == null ? '' : r.value);
        }
        const contentType = hdrs['content-type'] || '';
        const sized = sizeFromHeaders(hdrs, details.statusCode, details.url);
        // Pairing with a manifest is optional: a progressive signed video
        // (e.g. remote_control.php?...mp4 served as video/mp4) has no
        // manifest, but it is still a real media response worth reporting.
        const pair = noteMediaRequest(details.tabId, details.url, contentType);
        if (!viableMedia(details.url, contentType)) return;
        // Once the content script has reported the actively playing file,
        // only its streams are captured; unrelated background/ad media is
        // dropped. With no active media the legacy detection is unchanged.
        const active = activeMediaFor(details.tabId);
        const captured = offerCapture(details.tabId, details.url, { contentType });
        if (active && !captured) return;
        if (seenMedia(details.tabId, details.url)) return;
        const watched = typeof RequestWatcher.find === 'function'
          ? RequestWatcher.find(details.url) : null;
        // No response body is ever forwarded to the content script.
        await chrome.tabs.sendMessage(details.tabId, {
          type: 'mediaDetected',
          url: details.url,
          originUrl: (watched && watched.originUrl) || details.url,
          contentType,
          manifestUrl: pair ? pair.manifestUrl : undefined,
          segmentCount: pair ? pair.segments.size : 0,
          size: sized ? sized.size : undefined,
          sizeKind: sized ? sized.sizeKind : undefined,
          // Observed Content-Disposition name, so the content script can
          // show the server's real file name instead of only the page title.
          filename: dispositionFilename(hdrs['content-disposition']) || undefined,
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

// The native host rejects framed JSON over 256 KiB of UTF-8 bytes, and
// the body must share that frame with JSON escaping plus
// headers/cookies. Bound the SERIALIZED body well below it (escape-heavy
// text inflates several-fold in JSON, so character counts are unsafe)
// and REJECT oversized input outright: a truncated playlist is a
// partial manifest and must never be relayed.
// Same body-prefix classification as hls-hook.js: HLS (#EXTM3U) or DASH
// (<MPD>, optionally after an XML declaration), independent of URL/MIME.
function manifestKind(body) {
  const text = String(body || '').replace(/^\uFEFF/, '').trimStart();
  if (text.startsWith('#EXTM3U')) return 'hls';
  let rest = text;
  if (rest.startsWith('<?xml')) {
    const close = rest.indexOf('?>');
    if (close < 0) return '';
    rest = rest.slice(close + 2).trimStart();
  }
  if (rest.startsWith('<MPD')) return 'dash';
  return '';
}

function storeHlsBody(tabId, url, body) {
  const u = parseUrl(url);
  if (!u || typeof body !== 'string') return;
  if (jsonUtf8ByteLength(body) >= HLS_BODY_JSON_BUDGET_BYTES) return;
  const text = body;
  if (!manifestKind(text)) return;
  const now = Date.now();
  for (const [key, value] of hlsBodies) {
    if (now - value.time > HLS_TTL || hlsBodies.size >= HLS_CAP) hlsBodies.delete(key);
  }
  hlsBodies.set(tabId + '|' + u.href, {
    tabId, url: u.href, body: text, sig: bodySignature(text), time: now
  });
}

async function tryPairHls(tabId, url, senderTitle, senderUrl) {
  const u = parseUrl(url);
  if (!u) return;
  if (hasNonPublicLiteralHost(u)) return; // browser HLS captures are public-only too
  const key = tabId + '|' + u.href;
  const stored = hlsBodies.get(key);
  if (!stored) return;
  if (bodySignature(stored.body) !== stored.sig) { hlsBodies.delete(key); return; }
  const observed = RequestWatcher.findObserved(tabId, u.href);
  if (!observed) return; // never relay a body without a real 2xx response
  hlsBodies.delete(key); // one-shot

  // With a reported active file, a playlist from another file (background or
  // ad player) is never enqueued. Duplicates are already in the capture list.
  if (activeMediaFor(tabId) && !offerCapture(tabId, u.href, { source: 'hlsBody' })) return;

  const ctx = await tabContext(tabId, senderUrl || observed.initiator || '');
  const pair = currentMediaPair(tabId);
  const manifestMime = manifestKind(stored.body) === 'dash'
    ? 'application/dash+xml' : 'application/vnd.apple.mpegurl';
  const dto = buildCapture({
    captureId: newCaptureId(),
    method: observed.method || 'GET',
    url: observed.url || u.href,
    manifestUrl: (pair && pair.manifestUrl) || u.href,
    segmentCount: pair ? pair.segments.size : 0,
    originalUrl: (observed.originUrl && observed.originUrl !== u.href) ? observed.originUrl : '',
    sourceUrl: fullPageUrl(ctx.tabUrl, observed.initiator) ||
      observed.originUrl || '',
    referer: (observed.requestHeaders && observed.requestHeaders.Referer) || ctx.tabUrl || '',
    tabUrl: ctx.tabUrl,
    tabTitle: ctx.tabTitle,
    filename: mediaCaptureFilename({
      explicit: '',
      headers: observed.responseHeaders || {},
      url: observed.url || u.href,
      title: senderTitle || ctx.tabTitle || '',
      mime: manifestMime,
      body: stored.body
    }),
    // The sniffed body decides the manifest type, not the URL.
    mimeType: manifestKind(stored.body) === 'dash'
      ? 'application/dash+xml' : 'application/vnd.apple.mpegurl',
    // No fileSize: observed.size here is the playlist response's own byte
    // count, not a complete media payload, and manifests never carry one.
    status: observed.status,
    resourceType: observed.resourceType,
    requestHeaders: observed.requestHeaders || {},
    responseHeaders: observed.responseHeaders || {},
    cookies: observed.cookies,
    manifestBody: stored.body,
    observed: true,
    manual: false
  });

  // Final full-frame check on the exact wire shape (dto + action/id):
  // covered by nativeRequest's guard too, but reject here first so an
  // oversized playlist is dropped whole with no fallback attempt.
  if (exceedsNativeFrameBudget(Object.assign({}, dto, { action: 'media', id: 0 }))) return;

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
  if (!safeItems.length) return { ok: false, results: [], count: 0 };
  const pol = await getPolicy();
  const mapped = await mapLimited(safeItems, 8, async (item) => {
    const u = parseUrl(item && item.url);
    if (!u) return { dto: null, reason: 'unsupported URL' };
    if (hasNonPublicLiteralHost(u)) return { dto: null, reason: 'blocked non-public host' };
    if (isBlocked(u.href, pol)) return { dto: null, reason: 'blocked site' };
    // Prefer real observed evidence over fabricated manual headers. The DOM
    // (get_file) URL stays the durable job URL; the signed final URL is only a
    // hint. No probing fetch here -- it could consume a one-time token.
    const observed = typeof RequestWatcher.find === 'function'
      ? RequestWatcher.find(u.href) : null;
    if (observed) {
      const hdrs = observed.requestHeaders || {};
      const referer = (hdrs.Referer || hdrs.referer || '') || tabUrl || '';
      return {
        dto: buildCapture({
          method: observed.method || 'GET',
          url: u.href,
          finalUrl: observed.url || '',
          originalUrl: u.href,
          sourceUrl: tabUrl || observed.initiator || observed.frameUrl || u.href,
          referer: referer,
          tabUrl: tabUrl || '',
          tabTitle: tabTitle || '',
          filename: pickCaptureFilename({
            explicit: item.filename || '',
            headers: observed.responseHeaders || {},
            url: u.href,
            title: item.title || '',
            mime: item.mimeType || ''
          }),
          mimeType: item.mimeType || observed.responseHeaders &&
            (observed.responseHeaders['content-type'] ||
             observed.responseHeaders['Content-Type']) || '',
          fileSize: item.fileSize,
          sizeKind: item.sizeKind,
          status: observed.status,
          resourceType: observed.resourceType,
          requestHeaders: hdrs,
          originRequestHeaders: observed.originRequestHeaders || {},
          originCookies: observed.originCookies,
          // Response headers carry the server's Content-Disposition name.
          responseHeaders: observed.responseHeaders || {},
          cookies: observed.cookies,
          observed: true,
          manual: false
        }),
        reason: ''
      };
    }
    return {
      dto: buildCapture({
        method: 'GET',
        url: u.href,
        sourceUrl: tabUrl || u.href,
        referer: tabUrl || '',
        tabUrl: tabUrl || '',
        tabTitle: tabTitle || '',
        filename: pickCaptureFilename({
          explicit: item.filename || '',
          url: u.href,
          title: item.title || '',
          mime: item.mimeType || ''
        }),
        mimeType: item.mimeType || '',
        fileSize: item.fileSize,
        sizeKind: item.sizeKind,
        requestHeaders: manualHeaders(tabUrl),
        cookies: await cookieHeader(u.href),
        observed: false,
        manual: true
      }),
      reason: ''
    };
  });

  // Results are indexed to the ORIGINAL selection, including blocked/invalid
  // items, so the bulk page's per-row labels never shift.
  const results = safeItems.map((item, i) => ({
    ok: false,
    url: (item && item.url) || '',
    filename: (item && (item.filename || item.title)) || '',
    error: (mapped[i] && mapped[i].reason) || 'not accepted by native host'
  }));
  const validIndices = [];
  const valid = [];
  mapped.forEach((m, i) => {
    if (m && m.dto) { validIndices.push(i); valid.push(m.dto); }
  });

  if (valid.length) {
    let perResult = null;
    // Packaged path goes straight to bounded per-item enqueue. The
    // installed native "batch" action returns only an unindexed "items"
    // array (skipped entries shift indices), and one frame carrying up
    // to 200 DTOs with cookies/headers can exceed the host's 256 KiB
    // framed-input limit, dropping the port into backoff and losing the
    // whole fallback. Per-item frames stay bounded, each DTO already
    // carries a unique captureId, and postToApp enforces a durable
    // persisted-job ack for packaged enqueue replies. The batch action
    // is kept only for the legacy transport, where an aligned results
    // array (same length) is the only batch reply trusted.
    if (!NATIVE_PREVIEW) {
      const result = await postToApp('batch', {
        items: valid, tabUrl: tabUrl || '', tabTitle: tabTitle || ''
      });
      const detailed = (result && Array.isArray(result.results) &&
                        result.results.length === valid.length) ? result.results : null;
      if (detailed) {
        perResult = valid.map((dto, j) => {
          const r = detailed[j] || {};
          return { ok: r.ok !== false,
                   taskId: r.taskId != null ? r.taskId : r.id,
                   filename: r.filename || dto.filename };
        });
      }
    }
    if (!perResult) {
      const per = await mapLimited(valid, 6,
        (dto) => postToApp(enqueueActionFor(dto), dto));
      perResult = valid.map((dto, j) => {
        const r = per[j] || {};
        return { ok: NATIVE_PREVIEW ? provesPersistedJob(r) : !!(r && r.ok),
                 taskId: r.taskId != null ? r.taskId : r.id,
                 filename: r.filename || dto.filename };
      });
    }
    validIndices.forEach((origIndex, j) => {
      const r = perResult[j];
      const dto = valid[j];
      results[origIndex] = {
        ok: r.ok,
        url: dto.url,
        filename: r.filename || dto.filename,
        taskId: r.taskId
      };
      if (!r.ok) results[origIndex].error = 'not accepted by native host';
    });
  }

  const accepted = results.filter((r) => r.ok).length;
  return { ok: accepted > 0, results, count: accepted };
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
            tabTitle: (senderTab && senderTab.title) || message.tabTitle || '',
            useTitle: true,
            mime: message.mime,
            fileSize: message.fileSize,
            sizeKind: message.sizeKind,
            referer: senderTab && senderTab.url ? senderTab.url : pageUrl,
            pageUrl,
            tabId: (senderTab && typeof senderTab.id === 'number')
              ? senderTab.id : message.tabId
          });
          sendResponse(result);
          break;
        }
        case 'showFileInfo': {
          const u = parseUrl(message.url);
          if (!u) { sendResponse({ ok: false, error: 'unsupported URL' }); break; }
          if (hasNonPublicLiteralHost(u)) {
            sendResponse({ ok: false, error: 'blocked non-public host' }); break;
          }
          // Attach the browser's real observed evidence when available, so
          // the File Info row stores the durable URL (never just the signed
          // redirect target), the signed hint, the origin-leg headers and
          // the exact size -- the dialog probe and later refreshes replay
          // the request the browser actually made.
          const ev = observedEvidence(u.href);
          const split = durableSplit(u, ev);
          const senderTabId = (senderTab && typeof senderTab.id === 'number') ? senderTab.id : -1;
          const tabTitle = (senderTab && senderTab.title) || message.title || '';
          const pageSource = fullPageUrl(senderTab && senderTab.url, pageUrl) ||
            pageUrl;
          const filename = mediaCaptureFilename({
            explicit: message.filename || '',
            headers: ev ? ev.responseHeaders : {},
            url: split.url || u.href,
            title: tabTitle,
            mime: message.mime || (ev && ev.mimeType) || ''
          });
          // Deterministic idempotency key: the same tab + durable URL maps to
          // the same captureId, so repeated presses (or the native URL-level
          // fallback) resolve to one persisted prompt instead of a second one.
          const captureId = (typeof message.captureId === 'string' && message.captureId)
            ? message.captureId : captureIdFor('fi', senderTabId, split.url);
          const fi = {
            captureId,
            url: split.url,
            title: message.title || '',
            tabTitle,
            filename,
            mime: message.mime || (ev && ev.mimeType) || '',
            referer: pageUrl,
            source_url: pageSource,
            cookies: (ev && ev.cookies) || await cookieHeader(split.url),
            page_url: pageUrl
          };
          if (split.finalUrl) fi.finalUrl = split.finalUrl;
          if (ev) {
            if (ev.originUrl && ev.originUrl !== split.url) fi.originalUrl = ev.originUrl;
            fi.requestHeaders = ev.requestHeaders;
            fi.originRequestHeaders = ev.originRequestHeaders;
            if (ev.originCookies !== undefined) fi.originCookies = ev.originCookies;
            fi.responseHeaders = ev.responseHeaders;
            if (typeof ev.status === 'number') fi.status = ev.status;
          }
          const fiSize = validSize(message.fileSize != null ? message.fileSize : message.size);
          if (fiSize != null) { fi.fileSize = fiSize; fi.sizeKind = exactKind(message.sizeKind); }
          else if (ev && ev.size != null) { fi.fileSize = ev.size; fi.sizeKind = exactKind(ev.sizeKind); }
          // Shared persistent native port: no per-click host process spawn.
          // The id-fallback in connectNative keeps a rewritten reply bound to
          // this in-flight fileInfo request. Overlapping clicks for the same
          // captureId share one in-flight request and one native frame.
          const fileInfoKey = 'act:fileInfo:' + captureId;
          let sharedFileInfo = inflightPromises.get(fileInfoKey);
          if (!sharedFileInfo) {
            inflight.add(fileInfoKey);
            sharedFileInfo = nativeRequest('fileInfo', fi, 6000);
            inflightPromises.set(fileInfoKey, sharedFileInfo);
            const clearFileInfo = () => {
              inflight.delete(fileInfoKey);
              inflightPromises.delete(fileInfoKey);
            };
            sharedFileInfo.then(clearFileInfo, clearFileInfo);
          }
          const result = await sharedFileInfo;
          sendResponse(result);
          break;
        }
        case 'streamSizes': {
          if (hasNonPublicLiteralHost(message.url)) {
            sendResponse({ ok: false, error: 'blocked non-public host' }); break;
          }
          const result = await postToApp('streamSizes', {
            url: message.url,
            referer: pageUrl
          });
          sendResponse(result);
          break;
        }
        case 'probeSizes': {
          const urls = (Array.isArray(message.urls) ? message.urls.slice(0, 100) : [])
            .filter((item) => !hasNonPublicLiteralHost(item));
          if (!urls.length) {
            sendResponse({ ok: false, error: 'blocked non-public host', sizes: {} }); break;
          }
          // Forward the browser's real observed headers/cookies per URL so
          // the host probe replays the request the browser actually made
          // (signed/hotlink-protected media rejects the anonymous probe).
          // Evidence is bounded so the native frame stays far below the host
          // 256 KiB limit even for a 100-URL probe batch.
          const evidence = {};
          for (const url of urls) {
            const rec = typeof RequestWatcher.find === 'function' ? RequestWatcher.find(url) : null;
            if (!rec) continue;
            const entry = {};
            if (rec.requestHeaders && Object.keys(rec.requestHeaders).length) entry.headers = rec.requestHeaders;
            if (rec.cookies) entry.cookies = rec.cookies;
            if (!entry.headers && !entry.cookies) continue;
            evidence[url] = entry;
            if (jsonUtf8ByteLength(evidence) > 64 * 1024) {
              delete evidence[url];
              break;
            }
          }
          const probePayload = { urls, referer: pageUrl };
          if (Object.keys(evidence).length) probePayload.evidence = evidence;
          const result = await postToApp('probe', probePayload);
          sendResponse(result);
          break;
        }
        case 'downloadAll': {
          const items = (Array.isArray(message.items) ? message.items : []).map((c) => ({
            url: c.url,
            title: c.title,
            mimeType: c.mime,
            filename: c.filename,
            fileSize: c.fileSize != null ? c.fileSize : c.size,
            sizeKind: c.sizeKind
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
          tryPairHls(tabId, message.url,
            senderTab && senderTab.title, senderTab && senderTab.url);
          sendResponse({ ok: true });
          break;
        }
        case 'activeMedia': {
          // The content script tracks which <video>/<audio> is actually
          // playing and reports its currentSrc; a reset clears the tab.
          const tabId = (senderTab && typeof senderTab.id === 'number')
            ? senderTab.id
            : (typeof message.tabId === 'number' ? message.tabId : -1);
          if (message.reset) resetCaptureList(tabId);
          else setActiveMedia(tabId, message);
          sendResponse({ ok: true });
          break;
        }
        case 'captureList': {
          const tabId = (typeof message.tabId === 'number')
            ? message.tabId
            : (senderTab && typeof senderTab.id === 'number' ? senderTab.id : -1);
          sendResponse({ ok: true, items: captureListFor(tabId) });
          break;
        }
        case 'ping': {
          const result = await postToApp('ping', {});
          sendResponse(result);
          break;
        }
        case 'status': {
          // Refresh instead of trusting the last worker start. Connectivity is
          // measured against the native host only: the host cannot prove the
          // GUI is running, so no "desktop running" claim is made here.
          const hostConnected = !!(await syncWithApp());
          let counts = null;
          const info = await nativeRequest('status', { action: 'status' }, 2500);
          if (info && info.ok) {
            counts = { queued: info.queued || 0, active: info.active || 0,
                       completed: info.completed || 0 };
          }
          const pol = await getPolicy();
          const local = await chrome.storage.local.get({ incognitoAllowed: false });
          sendResponse({
            ok: hostConnected,
            connected: hostConnected,   // native host connectivity only
            hostConnected,
            scope: 'host',              // GUI/activation state is not observable
            transport: activeTransport,
            appVersion: pol.appVersion || '',
            incognitoAllowed: !!local.incognitoAllowed,
            counts,
            error: lastNativeError || undefined
          });
          break;
        }
        case 'reconnect': {
          // Explicit, bounded reconnection: clear backoff and try the native
          // host once. No HTTP is attempted and errors are reported honestly.
          resetNativeBackoff();
          const ok = !!(await syncWithApp());
          sendResponse({ ok, connected: ok, error: lastNativeError || undefined });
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

let menusReady = false;
let menusPromise = null;
// removeAll() is asynchronous: creating the fixed IDs before removal
// completes races the still-existing entries and surfaces duplicate-id
// runtime.lastError noise. Sequence removal -> creation, support both
// the callback and Promise shapes of the MV3 APIs, swallow lastError on
// every path, and run at most once per worker instance (the flag resets
// on worker restart, when initialize() calls this again).
function ensureContextMenus() {
  if (menusReady) return menusPromise || Promise.resolve();
  menusReady = true;
  menusPromise = (async () => {
    try {
      if (chrome.contextMenus && typeof chrome.contextMenus.removeAll === 'function') {
        await new Promise((resolve) => {
          let settled = false;
          const done = () => {
            if (settled) return;
            settled = true;
            try { void chrome.runtime.lastError; } catch (e) { /* ignore */ }
            resolve();
          };
          let maybe;
          try { maybe = chrome.contextMenus.removeAll(done); } catch (e) { done(); return; }
          if (maybe && typeof maybe.then === 'function') maybe.then(done, done);
          else if (!settled) setTimeout(done, 250); // bounded grace for callback-style shims
        });
      }
    } catch (e) { /* optional */ }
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
      try {
        const created = chrome.contextMenus.create(menu);
        if (created && typeof created.then === 'function') {
          await created.catch(() => { try { void chrome.runtime.lastError; } catch (e) { /* ignore */ } });
        } else {
          try { void chrome.runtime.lastError; } catch (e) { /* ignore */ }
        }
      } catch (e) { /* already exists */ }
    }
  })();
  return menusPromise;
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
