/* Popup UI: native messaging host status, capture toggles, bulk picker and
 * quick "add current page".
 *
 * The native messaging host (com.mydm.host) is not the MyDM desktop window.
 * It can persist a queue row while the desktop window is closed, and it has
 * no command to launch or focus the desktop app.  This popup therefore has no
 * "open app" link, never calls an HTTP endpoint, and never claims the desktop
 * app was opened. */

const SIZE_KINDS = ['EXACT', 'AVERAGE', 'PEAK', 'UNKNOWN'];
const HOST_NAME = 'com.mydm.host';
const STATUS_CONNECTED = '\u25cf Native messaging host connected';
const STATUS_OFFLINE = '\u25cf Native messaging host not connected';
const MANUAL_ACCEPTED = '\u25cf Added to MyDM queue';
const MANUAL_REJECTED = '\u25cf MyDM host rejected the request';
const MANUAL_UNAVAILABLE = '\u25cf Native messaging host not connected or unavailable';
/* Worker/host error strings are classified, never rendered: a reply that
 * reports the host is missing/disconnected/timeout means unavailable; any
 * other explicit failure means the host answered and rejected the request. */
const UNAVAILABLE_ERROR = /disconnect|not connected|unavailable|offline|no native|no host|timeout|timed out|send failed|connect failed|failed to connect|could not connect|not responding|no response|unreachable|connection refused|host not found|port closed/i;

function manualOutcome(result) {
  if (!result || typeof result !== 'object') return 'unavailable';
  if (result.ok) return 'accepted';
  const error = typeof result.error === 'string' ? result.error.trim() : '';
  if (error) return UNAVAILABLE_ERROR.test(error) ? 'unavailable' : 'rejected';
  return result.ok === false ? 'rejected' : 'unavailable';
}

/* Only known skip reasons are rendered, as fixed labels.  Anything else is
 * shown generically so a URL, token or unexpected string can never reach the
 * popup from the skip ring. */
const SKIP_REASON_LABELS = {
  MANIFEST: 'Streaming manifest skipped (not a single file)',
  MANIFEST_UNSUPPORTED: 'Streaming manifest skipped (not a single file)',
  STREAM_MANIFEST: 'Streaming manifest skipped (not a single file)',
  HLS_MANIFEST: 'HLS playlist skipped (not a single file)',
  DASH_MANIFEST: 'DASH manifest skipped (not a single file)',
  SEGMENT: 'Stream segment skipped',
  STREAM_SEGMENT: 'Stream segment skipped',
  HLS_SEGMENT: 'HLS segment skipped',
  DASH_SEGMENT: 'DASH segment skipped',
  RANGE: 'Partial (range) request skipped',
  PARTIAL: 'Partial response skipped',
  BLOB: 'In-memory blob skipped',
  EMPTY: 'Empty response skipped',
  UNSUPPORTED: 'Unsupported request skipped',
  DISABLED: 'Capture disabled by settings',
  BLOCKED: 'Blocked by settings',
  NO_EVIDENCE: 'No observed GET request evidence, skipped',
  NO_OBSERVED_REQUEST: 'No observed GET request evidence, skipped',
  NOT_OBSERVED: 'No observed GET request evidence, skipped',
  UNOBSERVED: 'No observed GET request evidence, skipped',
  NON_GET: 'Non-GET request skipped',
  HTTP_ERROR: 'Server error response skipped',
  TOO_LARGE: 'Response too large, skipped',
  PRIVATE_HOST: 'Private or local host skipped'
};

function validSize(value) {
  const n = Number(value);
  return (typeof value === 'number' || typeof value === 'string') &&
    isFinite(n) && n > 0 ? n : 0;
}

function formatBytes(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0, v = bytes;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v.toFixed(0) : v.toFixed(2)) + ' ' + units[i];
}

function sizeKindOf(value) {
  const k = String(value || '').trim().toUpperCase();
  return SIZE_KINDS.indexOf(k) >= 0 ? k : '';
}

/* Never show a raw byte count as if it were a verified complete size:
 * EXACT is measured, AVERAGE/PEAK are manifest estimates, anything else is
 * explicitly marked as an unknown size type. */
function sizeText(entry) {
  const size = validSize(entry && entry.size);
  if (!size) return '';
  const base = formatBytes(size);
  const kind = sizeKindOf(entry && entry.sizeKind);
  if (kind === 'EXACT') return base + ' (exact)';
  if (kind === 'AVERAGE') return '~' + base + ' (average)';
  if (kind === 'PEAK') return '~' + base + ' (peak)';
  return base + ' (size type unknown)';
}

/* Only the hostname is used as a fallback label, never the full URL, path or
 * query string (which can carry tokens). */
function safeHost(url) {
  try {
    const u = new URL(String(url || ''));
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return '';
    return u.hostname.slice(0, 80);
  } catch (e) {
    return '';
  }
}

function safeName(entry) {
  const raw = String((entry && entry.filename) || '');
  // Basename only, minus any query/fragment suffix (a filename copied
  // from a signed URL can carry "?token=..." after the visible name).
  const base = (raw.split(/[\\/]/).pop() || '').split(/[?#]/)[0];
  const clean = base.replace(/[\x00-\x1f\x7f]/g, '').replace(/\s+/g, ' ').trim();
  if (clean) return clean.slice(0, 80);
  return safeHost(entry && entry.url) || 'capture';
}

function formatTime(time) {
  if (typeof time !== 'number' || !isFinite(time) || time <= 0) return '';
  try {
    return new Date(time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch (e) {
    return '';
  }
}

function skipReasonLabel(reason) {
  const key = String(reason == null ? '' : reason).trim().toUpperCase()
    .replace(/[^A-Z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  return SKIP_REASON_LABELS[key] || 'Skipped (reason not shown)';
}

function recentText(entry) {
  const parts = [safeName(entry)];
  const size = sizeText(entry);
  if (size) parts.push(size);
  if (!entry.ok) parts.push('failed');
  const time = formatTime(entry.time);
  if (time) parts.push(time);
  return parts.join(' \u00b7 ');
}

function skipText(entry) {
  const parts = [skipReasonLabel(entry && entry.reason)];
  const time = formatTime(entry && entry.time);
  if (time) parts.push(time);
  return parts.join(' \u00b7 ');
}

function captureText(entry) {
  const parts = [safeName(entry)];
  const quality = String((entry && entry.quality) || '').trim();
  if (quality) parts.push(quality.slice(0, 16));
  return parts.join(' \u00b7 ');
}

document.addEventListener('DOMContentLoaded', async () => {
  const statusEl = document.getElementById('status');
  const metaEl = document.getElementById('meta');
  const countsEl = document.getElementById('counts');
  const recentEl = document.getElementById('recent');
  const skipsEl = document.getElementById('recentSkips');
  const capture = document.getElementById('capture');
  const detect = document.getElementById('detect');
  const hls = document.getElementById('hls');
  const hostInfoEl = document.getElementById('hostinfo');

  let state;
  try {
    state = await chrome.storage.local.get({
      captureDownloads: true,
      detectMedia: true,
      hlsBridge: false,
      recentCaptures: [],
      recentSkips: [],
      incognitoAllowed: false
    });
  } catch (e) {
    // Context invalidated / storage unavailable: fall back to defaults
    // instead of leaving the popup stuck on "Checking..." forever.
    state = { captureDownloads: true, detectMedia: true, hlsBridge: false,
              recentCaptures: [], recentSkips: [] };
  }
  capture.checked = state.captureDownloads;
  detect.checked = state.detectMedia;
  hls.checked = state.hlsBridge;
  if (hostInfoEl) hostInfoEl.textContent = 'Native messaging host: ' + HOST_NAME;

  function renderRecent(list) {
    recentEl.textContent = '';
    for (const entry of (Array.isArray(list) ? list.slice(-5).reverse() : [])) {
      if (!entry || typeof entry !== 'object') continue;
      const item = document.createElement('li');
      item.className = entry.ok ? 'ok' : 'bad';
      item.textContent = recentText(entry);
      recentEl.appendChild(item);
    }
  }

  function renderSkips(list) {
    if (!skipsEl) return;
    skipsEl.textContent = '';
    for (const entry of (Array.isArray(list) ? list.slice(-5).reverse() : [])) {
      if (!entry || typeof entry !== 'object') continue;
      const item = document.createElement('li');
      item.className = 'skip';
      item.textContent = skipText(entry);
      skipsEl.appendChild(item);
    }
  }

  renderRecent(state.recentCaptures);
  renderSkips(state.recentSkips);

  // Captured streams of the actively playing file, from the worker.  The list
  // stays collapsed until Download is pressed with more than one entry, so a
  // multi-file download is never started invisibly.
  const captureListEl = document.getElementById('captureList');
  const captureDownloadEl = document.getElementById('captureDownload');
  let captureEntries = [];
  let captureRenderedSignature = '';
  let captureSentSignature = '';
  let captureSending = false;

  function captureSignature(list) {
    return list.map((entry) => entry.url + '|' + String(entry.quality || '')).join('\n');
  }

  function renderCaptureList(items) {
    captureEntries = (Array.isArray(items) ? items : []).filter((entry) =>
      entry && typeof entry.url === 'string' && /^https?:\/\//i.test(entry.url));
    // A changed list (new stream/quality) re-enables the Download guard.
    const nextSignature = captureSignature(captureEntries);
    if (nextSignature !== captureRenderedSignature) captureSentSignature = '';
    captureRenderedSignature = nextSignature;
    captureListEl.textContent = '';
    for (const entry of captureEntries) {
      const item = document.createElement('li');
      item.textContent = captureText(entry);
      captureListEl.appendChild(item);
    }
    captureDownloadEl.disabled = !captureEntries.length;
    captureListEl.hidden = true;
    captureDownloadEl.setAttribute('aria-expanded', 'false');
  }

  try {
    let [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab && typeof tab.id === 'number') {
      const reply = await chrome.runtime.sendMessage({ type: 'captureList', tabId: tab.id });
      if (reply && Array.isArray(reply.items)) renderCaptureList(reply.items);
    }
  } catch (e) { /* host unavailable: Download stays disabled */ }

  captureDownloadEl.addEventListener('click', async () => {
    if (!captureEntries.length) return;
    if (captureEntries.length > 1) {
      // Multiple captured files: reveal the list instead of downloading
      // invisibly.  Pressing Download again keeps it open.
      captureListEl.hidden = false;
      captureDownloadEl.setAttribute('aria-expanded', 'true');
    }
    // One request per URL + quality: never duplicate a download.
    const seen = new Set();
    const chosen = captureEntries.filter((entry) => {
      const key = entry.url + '|' + String(entry.quality || '');
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    const signature = captureSignature(chosen);
    // Bounded in-flight/sent guard: the same batch is sent at most once
    // until the capture list changes or the send fails.
    if (captureSending || (chosen.length > 1 && captureSentSignature === signature)) return;
    let tab = null;
    try { [tab] = await chrome.tabs.query({ active: true, currentWindow: true }); }
    catch (e) { tab = null; }
    const pageUrl = (tab && tab.url) || '';
    captureSending = true;
    try {
      if (chosen.length === 1) {
        await chrome.runtime.sendMessage({
          type: 'download',
          url: chosen[0].url,
          filename: chosen[0].filename || '',
          title: chosen[0].label || chosen[0].quality || 'captured stream',
          tabId: tab && tab.id,
          tabTitle: (tab && tab.title) || '',
          pageUrl
        });
      } else {
        const reply = await chrome.runtime.sendMessage({
          type: 'bulkDownload',
          items: chosen.map((entry) => ({
            url: entry.url,
            title: entry.label || entry.quality || '',
            filename: entry.filename || ''
          })),
          tabUrl: pageUrl,
          tabTitle: (tab && tab.title) || ''
        });
        if (reply === undefined) throw new Error('no reply');
        captureSentSignature = signature;
      }
    } catch (e) {
      captureSentSignature = ''; // allow a retry after a failed send
    } finally {
      captureSending = false;
    }
  });

  // Ask the worker to refresh its connection instead of trusting the last
  // worker start, then show transport, version, counts and incognito state.
  // "connected" only means the native messaging host answered; the desktop
  // window may still be closed.
  try {
    const status = await chrome.runtime.sendMessage({ type: 'status' });
    const connected = !!(status && status.connected);
    statusEl.textContent = connected ? STATUS_CONNECTED : STATUS_OFFLINE;
    statusEl.className = 'status ' + (connected ? 'on' : 'off');
    const parts = [];
    if (status && status.transport) parts.push('via ' + String(status.transport).slice(0, 32));
    if (status && status.appVersion) parts.push('v' + String(status.appVersion).slice(0, 32));
    if (status && status.incognitoAllowed === false) parts.push('incognito off');
    metaEl.textContent = parts.join(' \u00b7 ');
    const counts = status && status.counts;
    countsEl.textContent = counts
      ? `Host queue: queued ${counts.queued || 0} \u00b7 active ${counts.active || 0} \u00b7 completed ${counts.completed || 0}`
      : '';
  } catch (e) {
    statusEl.textContent = STATUS_OFFLINE;
    statusEl.className = 'status off';
  }
  try {
    const fresh = await chrome.storage.local.get({ recentCaptures: [], recentSkips: [] });
    renderRecent(fresh.recentCaptures);
    renderSkips(fresh.recentSkips);
  } catch (e) { /* keep the already rendered rings */ }

  capture.addEventListener('change', () =>
    chrome.storage.local.set({ captureDownloads: capture.checked }));
  detect.addEventListener('change', () =>
    chrome.storage.local.set({ detectMedia: detect.checked }));
  hls.addEventListener('change', () =>
    chrome.storage.local.set({ hlsBridge: hls.checked }));

  document.getElementById('bulk').addEventListener('click', async () => {
    let tab = null;
    try { [tab] = await chrome.tabs.query({ active: true, currentWindow: true }); }
    catch (e) { tab = null; }
    if (!tab || !tab.id || !/^https?:/i.test(tab.url || '')) {
      statusEl.textContent = 'Open a web page first';
      statusEl.className = 'status off';
      return;
    }
    await chrome.tabs.create({
      url: chrome.runtime.getURL('bulk.html') + '?tabId=' + encodeURIComponent(tab.id)
    });
    window.close();
  });

  document.getElementById('addpage').addEventListener('click', async () => {
    let tab = null;
    try { [tab] = await chrome.tabs.query({ active: true, currentWindow: true }); }
    catch (e) { tab = null; }
    if (!tab || !tab.id || !/^https?:/i.test(tab.url || '')) return;
    let result = null;
    try {
      result = await chrome.runtime.sendMessage({
        type: 'download',
        url: tab.url,
        title: tab.title || 'page',
        pageUrl: tab.url
      });
    } catch (e) {
      result = null;
    }
    const outcome = manualOutcome(result);
    if (outcome === 'accepted') {
      statusEl.textContent = MANUAL_ACCEPTED;
      statusEl.className = 'status on';
    } else if (outcome === 'rejected') {
      statusEl.textContent = MANUAL_REJECTED;
      statusEl.className = 'status off';
    } else {
      statusEl.textContent = MANUAL_UNAVAILABLE;
      statusEl.className = 'status off';
    }
  });
});
