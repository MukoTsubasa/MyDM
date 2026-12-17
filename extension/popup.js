/* Popup UI: status, capture toggles, bulk picker and quick "add current page". */

document.addEventListener('DOMContentLoaded', async () => {
  const statusEl = document.getElementById('status');
  const capture = document.getElementById('capture');
  const detect = document.getElementById('detect');
  const hls = document.getElementById('hls');
  const appUrlEl = document.getElementById('appurl');

  const state = await chrome.storage.local.get({
    captureDownloads: true,
    detectMedia: true,
    hlsBridge: false,
    appUrl: 'http://127.0.0.1:20260'
  });
  capture.checked = state.captureDownloads;
  detect.checked = state.detectMedia;
  hls.checked = state.hlsBridge;
  appUrlEl.textContent = 'Engine: ' + state.appUrl;

  try {
    const status = await chrome.runtime.sendMessage({ type: 'status' });
    const online = !!(status && status.ok);
    statusEl.textContent = online ? '● Desktop app is running' : '';
    statusEl.className = 'status ' + (online ? 'on' : 'off');
  } catch (e) {
    statusEl.textContent = '';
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
    if (!tab || !/^https?:/i.test(tab.url || '')) return;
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
