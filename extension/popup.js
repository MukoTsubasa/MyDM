/* Popup UI: status, capture toggles, bulk picker and quick "add current page". */

document.addEventListener('DOMContentLoaded', async () => {
  const statusEl = document.getElementById('status');
  const metaEl = document.getElementById('meta');
  const countsEl = document.getElementById('counts');
  const recentEl = document.getElementById('recent');
  const capture = document.getElementById('capture');
  const detect = document.getElementById('detect');
  const hls = document.getElementById('hls');
  const appUrlEl = document.getElementById('appurl');

  const state = await chrome.storage.local.get({
    captureDownloads: true,
    detectMedia: true,
    hlsBridge: false,
    appUrl: 'http://127.0.0.1:20260',
    recentCaptures: [],
    incognitoAllowed: false
  });
  capture.checked = state.captureDownloads;
  detect.checked = state.detectMedia;
  hls.checked = state.hlsBridge;
  appUrlEl.textContent = 'Engine: ' + state.appUrl;

  function renderRecent(list) {
    recentEl.textContent = '';
    for (const entry of (Array.isArray(list) ? list.slice(-5).reverse() : [])) {
      const item = document.createElement('li');
      item.className = entry.ok ? 'ok' : '';
      item.textContent = (entry.filename || entry.url || '') +
        (entry.ok ? '' : ' (failed)');
      item.title = entry.url || '';
      recentEl.appendChild(item);
    }
  }
  renderRecent(state.recentCaptures);

  // Ask the worker to refresh its connection instead of trusting the last
  // worker start, then show transport, version, counts and incognito state.
  try {
    const status = await chrome.runtime.sendMessage({ type: 'status' });
    const online = !!(status && status.connected);
    statusEl.textContent = online ? '● Desktop app is running' : '● Desktop app is offline';
    statusEl.className = 'status ' + (online ? 'on' : 'off');
    const parts = [];
    if (status && status.transport) parts.push('via ' + status.transport);
    if (status && status.appVersion) parts.push('v' + status.appVersion);
    if (status && status.incognitoAllowed === false) parts.push('incognito off');
    metaEl.textContent = parts.join(' · ');
    const counts = status && status.counts;
    countsEl.textContent = counts
      ? `Queued ${counts.queued} · Active ${counts.active} · Completed ${counts.completed}`
      : '';
    if (status && status.ok) {
      const fresh = await chrome.storage.local.get({ recentCaptures: [] });
      renderRecent(fresh.recentCaptures);
    }
  } catch (e) {
    statusEl.textContent = '● Desktop app is offline';
    statusEl.className = 'status off';
  }

  capture.addEventListener('change', () =>
    chrome.storage.local.set({ captureDownloads: capture.checked }));
  detect.addEventListener('change', () =>
    chrome.storage.local.set({ detectMedia: detect.checked }));
  hls.addEventListener('change', () =>
    chrome.storage.local.set({ hlsBridge: hls.checked }));

  document.getElementById('openapp').addEventListener('click', (event) => {
    event.preventDefault();
    chrome.tabs.create({ url: state.appUrl.replace(/\/+$/, '') + '/' });
  });

  document.getElementById('bulk').addEventListener('click', async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id || !/^https?:/i.test(tab.url || '')) {
      statusEl.textContent = '● Open a web page first';
      statusEl.className = 'status off';
      return;
    }
    await chrome.tabs.create({
      url: chrome.runtime.getURL('bulk.html') + '?tabId=' + encodeURIComponent(tab.id)
    });
    window.close();
  });

  document.getElementById('addpage').addEventListener('click', async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !tab.id || !/^https?:/i.test(tab.url || '')) return;
    const result = await chrome.runtime.sendMessage({
      type: 'download',
      url: tab.url,
      title: tab.title || 'page',
      pageUrl: tab.url
    });
    statusEl.textContent = result && result.ok ? '● Queued in desktop app' : '● Could not queue';
    statusEl.className = 'status ' + (result && result.ok ? 'on' : 'off');
  });
});
