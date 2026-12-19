/* Firefox WebExtension background script. Uses the promise-based browser.* API. */

const NATIVE_PREVIEW = browser.runtime.getManifest().short_name === 'MyDM Native';
const HOST_NAME = NATIVE_PREVIEW ? 'com.mydm.preview.host' : 'com.mydm.host';
const DEFAULT_APP_URL = 'http://127.0.0.1:20260';

browser.storage.local.get({
  appUrl: DEFAULT_APP_URL, captureDownloads: true, detectMedia: true
}).then((defaults) => {
  if (!defaults._initialized) {
    browser.storage.local.set({ ...defaults, _initialized: true });
  }
});

/* ------------------------------------------------------------------ */
/* transport: native messaging with HTTP IPC fallback                  */
/* ------------------------------------------------------------------ */
let nativePort = null;
let nativeEnabled = true;
let nextId = 1;
const pending = new Map();

function connectNative() {
  if (!nativeEnabled) return null;
  if (nativePort) return nativePort;
  try {
    nativePort = browser.runtime.connectNative(HOST_NAME);
    nativePort.onMessage.addListener((msg) => {
      const resolve = pending.get(msg && msg.id);
      if (resolve) { pending.delete(msg.id); resolve(msg); }
    });
    nativePort.onDisconnect.addListener(() => {
      pending.forEach((resolve) => resolve({ ok: false }));
      pending.clear();
      nativePort = null;
    });
    return nativePort;
  } catch (e) {
    nativeEnabled = false;
    return null;
  }
}

async function httpPost(path, body) {
  const { appUrl } = await browser.storage.local.get({ appUrl: DEFAULT_APP_URL });
  try {
    const response = await fetch((appUrl || DEFAULT_APP_URL) + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    return response.ok ? await response.json() : { ok: false };
  } catch (e) {
    return { ok: false, error: String(e) };
  }
}

async function postToApp(path, payload) {
  const port = connectNative();
  if (port) {
    const result = await new Promise((resolve) => {
      const id = nextId++;
      const timer = setTimeout(() => { pending.delete(id); resolve({ ok: false }); }, 6000);
      pending.set(id, (msg) => { clearTimeout(timer); resolve(msg); });
      try { port.postMessage({ id, ...payload }); }
      catch (e) { clearTimeout(timer); pending.delete(id); resolve({ ok: false }); }
    });
    if (result && result.ok) return result;
  }
  return NATIVE_PREVIEW ? { ok: false, error: 'Native host unavailable' } : httpPost(path, payload);
}

async function sendToApp(payload) {
  return postToApp('/enqueue', payload);
}

async function pingApp() {
  if (NATIVE_PREVIEW) return postToApp('/ping', { action: 'ping' });
  const { appUrl } = await browser.storage.local.get({ appUrl: DEFAULT_APP_URL });
  try {
    const response = await fetch((appUrl || DEFAULT_APP_URL) + '/ping', { cache: 'no-store' });
    return { ok: response.ok, appUrl: appUrl || DEFAULT_APP_URL };
  } catch (e) {
    return { ok: false, appUrl: appUrl || DEFAULT_APP_URL };
  }
}

async function cookiesFor(url) {
  try {
    const cookies = await browser.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join('; ');
  } catch (e) { return ''; }
}

function clean(name) {
  return String(name || '').replace(/[<>:"\\|?*\x00-\x1f]/g, '_')
    .replace(/\s+/g, ' ').trim().slice(0, 140);
}

async function enqueue({ url, filename, referer, source }) {
  if (!/^https?:\/\//i.test(url || '')) return { ok: false };
  const result = await sendToApp({
    action: 'enqueue',
    captureId: crypto.randomUUID(),
    url,
    filename: clean(filename),
    referer: referer || '',
    source_url: source || referer || '',
    cookies: await cookiesFor(url),
    media: false
  });
  if (result && result.ok && browser.notifications) {
    browser.notifications.create({
      type: 'basic', iconUrl: browser.runtime.getURL('icons/icon48.png'),
      title: 'MyDM', message: `Queued: ${clean(filename) || new URL(url).hostname}`
    });
  }
  return result;
}

/* Capture downloads -------------------------------------------------- */
browser.downloads.onCreated.addListener(async (item) => {
  const { captureDownloads } = await browser.storage.local.get({ captureDownloads: true });
  if (!captureDownloads || !item || !/^https?:\/\//i.test(item.url || '')) return;
  const name = item.filename ? item.filename.split(/[\\/]/).pop() : '';
  const result = await enqueue({ url: item.url, filename: name, referer: item.referrer,
                                 source: item.referrer });
  if (result && result.ok) {
    try { await browser.downloads.cancel(item.id); await browser.downloads.erase({ id: item.id }); }
    catch (e) { /* already done */ }
  }
});

/* Network sniffing: media responses that never reach the DOM ---------- */
try {
  browser.webRequest.onHeadersReceived.addListener((details) => {
    if (!details.tabId || details.tabId < 0) return;
    const header = (details.responseHeaders || []).find(
      (h) => h.name && h.name.toLowerCase() === 'content-type');
    const type = header ? (header.value || '') : '';
    if (!/^(video|audio)\//i.test(type) && !/mpegurl|dash\+xml/i.test(type)) return;
    browser.tabs.sendMessage(details.tabId, {
      type: 'mediaDetected', url: details.url, contentType: type,
    }).catch(() => {});
  }, { urls: ['<all_urls>'] }, ['responseHeaders']);
} catch (e) { /* webRequest unavailable */ }

/* Messages from content script / popup -------------------------------- */
browser.runtime.onMessage.addListener(async (message, sender) => {
  if (!message || typeof message !== 'object') return Promise.resolve({ ok: false });
  if (message.type === 'download') {
    let filename = message.filename;
    if (!filename && message.title) {
      const ext = /\.(m3u8|mpd|mkv|webm|mp3)(\?|$)/i.test(message.url || '') ? 'mp4' : 'mp4';
      filename = clean(message.title) + '.' + ext;
    }
    const referer = (sender.tab && sender.tab.url) || message.pageUrl;
    return enqueue({ url: message.url, filename, referer, source: referer });
  }
  if (message.type === 'showFileInfo') {
    const referer = (sender.tab && sender.tab.url) || message.pageUrl;
    const filename = clean(message.title || '') + '.mp4';
    return postToApp('/file-info', {
      action: 'fileInfo', url: message.url, filename,
      title: message.title || '', mime: message.mime || '',
      referer: referer || '', source_url: referer || '',
      cookies: '', page_url: message.pageUrl || ''
    });
  }
  if (message.type === 'streamSizes') {
    const referer = (sender.tab && sender.tab.url) || '';
    return postToApp('/stream-sizes', {
      action: 'streamSizes', url: message.url, referer: message.pageUrl || referer });
  }
  if (message.type === 'probeSizes') {
    const referer = (sender.tab && sender.tab.url) || '';
    return postToApp('/probe', { action: 'probe', urls: message.urls || [], referer });
  }
  if (message.type === 'downloadAll') {
    const items = message.items || [];
    for (const item of items) {
      await enqueue({ url: item.url,
        filename: clean(item.title || '') + '.mp4',
        referer: item.pageUrl, source: item.pageUrl });
    }
    return { ok: true, count: items.length };
  }
  if (message.type === 'ping' || message.type === 'status') return pingApp();
  return Promise.resolve({ ok: false });
});

/* Context menu -------------------------------------------------------- */
browser.contextMenus.create({
  id: 'mydm-download', title: 'Download with MyDM',
  contexts: ['link', 'video', 'audio', 'selection', 'page', 'image']
});
browser.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== 'mydm-download') return;
  const url = info.linkUrl || info.srcUrl ||
    (info.selectionText && /^https?:\/\//i.test(info.selectionText.trim())
      ? info.selectionText.trim() : null) || (tab && tab.url);
  if (url) await enqueue({ url, filename: '', referer: tab && tab.url });
});
