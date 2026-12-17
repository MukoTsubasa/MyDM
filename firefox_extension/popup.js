document.addEventListener('DOMContentLoaded', async () => {
  const status = document.getElementById('status');
  const capture = document.getElementById('capture');
  const state = await browser.storage.local.get({
    appUrl: 'http://127.0.0.1:20260', captureDownloads: true
  });
  capture.checked = state.captureDownloads;
  document.getElementById('appurl').textContent = 'Engine: ' + state.appUrl;
  capture.addEventListener('change', () =>
    browser.storage.local.set({ captureDownloads: capture.checked }));

  const reply = await browser.runtime.sendMessage({ type: 'status' });
  status.textContent = reply && reply.ok ? '● Desktop app is running' : '';
  status.className = 'status ' + (reply && reply.ok ? 'on' : 'off');

  document.getElementById('addpage').addEventListener('click', async () => {
    const tabs = await browser.tabs.query({ active: true, currentWindow: true });
    const tab = tabs[0];
    if (!tab || !/^https?:/.test(tab.url || '')) return;
    const result = await browser.runtime.sendMessage({
      type: 'download', url: tab.url, title: tab.title || 'page', pageUrl: tab.url
    });
    status.textContent = result && result.ok ? '● Queued in desktop app' : '● Could not queue';
  });
});
