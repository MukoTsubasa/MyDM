/* MyDM HLS body bridge (MAIN world, opt-in, bounded).
 *
 * This script runs in the page's own JS world so it can see the responses the
 * player actually consumed.  It only inspects successful .m3u8/mpegurl
 * responses, reads at most 256KB, and relays only text that starts with
 * #EXTM3U.  Every hook is wrapped so a failure can never break the page.
 * Playlist text is never logged and is only relayed through the DOM event
 * consumed by content.js -> background -> app.
 */
(() => {
  'use strict';
  if (window.__mydm_hls_hook__) return;
  window.__mydm_hls_hook__ = true;

  const MAX_BYTES = 256 * 1024;
  const EVENT = 'mydm-hls-body';
  const pathHasM3u8 = (url) => {
    try {
      const u = new URL(url, location.href);
      return /\.m3u8(?:\/)?(?:[?#]|$)/i.test(u.pathname);
    } catch (e) { return false; }
  };
  const isMpegUrl = (ct) => /mpegurl/i.test(String(ct || ''));

  function relay(rawUrl, body) {
    try {
      if (typeof body !== 'string') return;
      const text = body.slice(0, MAX_BYTES);
      if (!text.startsWith('#EXTM3U')) return;
      let absolute = '';
      try { absolute = new URL(rawUrl, location.href).href; } catch (e) { absolute = String(rawUrl); }
      window.dispatchEvent(new CustomEvent(EVENT, {
        detail: JSON.stringify({ url: absolute, body: text })
      }));
    } catch (e) { /* never break the page */ }
  }

  async function readCapped(response) {
    try {
      if (!response) return '';
      if (!response.body || typeof response.body.getReader !== 'function') {
        const text = await response.text();
        return String(text).slice(0, MAX_BYTES);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let out = '';
      let total = 0;
      try {
        for (;;) {
          const chunk = await reader.read();
          if (chunk.done) break;
          if (chunk.value) {
            total += chunk.value.byteLength;
            if (total > MAX_BYTES) {
              try { reader.cancel(); } catch (e) { /* ignore */ }
              break;
            }
            out += decoder.decode(chunk.value, { stream: true });
          }
        }
        out += decoder.decode();
      } catch (e) {
        try { reader.cancel(); } catch (e2) { /* ignore */ }
        return '';
      }
      return out.slice(0, MAX_BYTES);
    } catch (e) { return ''; }
  }

  /* fetch ------------------------------------------------------------- */
  try {
    const origFetch = window.fetch;
    if (typeof origFetch === 'function') {
      window.fetch = function (input, init) {
        const result = origFetch.apply(this, arguments);
        try {
          const raw = (typeof input === 'string') ? input :
            (input && typeof input.url === 'string' ? input.url : '');
          const method = String((init && init.method) ||
            (input && input.method) || 'GET').toUpperCase();
          if (raw && method === 'GET') {
            Promise.resolve(result).then((response) => {
              if (!response || !response.ok) return;
              const ct = response.headers && response.headers.get ?
                response.headers.get('content-type') : '';
              if (!pathHasM3u8(raw) && !isMpegUrl(ct)) return;
              // Reading a clone keeps the player's own response untouched.
              const clone = response.clone ? response.clone() : null;
              if (!clone) return;
              return readCapped(clone).then((text) => relay(raw, text));
            }).catch(() => {});
          }
        } catch (e) { /* ignore */ }
        return result;
      };
    }
  } catch (e) { /* ignore */ }

  /* XMLHttpRequest ---------------------------------------------------- */
  try {
    const XHR = window.XMLHttpRequest;
    if (XHR && XHR.prototype) {
      const origOpen = XHR.prototype.open;
      const origSend = XHR.prototype.send;
      XHR.prototype.open = function (method, url) {
        try {
          this.__mydmMeta = {
            method: String(method || 'GET').toUpperCase(),
            url: String(url || '')
          };
        } catch (e) { /* ignore */ }
        return origOpen.apply(this, arguments);
      };
      XHR.prototype.send = function () {
        try {
          const self = this;
          self.addEventListener('load', function () {
            try {
              if (self.status < 200 || self.status >= 300) return;
              const meta = self.__mydmMeta || {};
              if (meta.method && meta.method !== 'GET') return;
              const raw = self.responseURL || meta.url || '';
              let ct = '';
              try {
                if (typeof self.getResponseHeader === 'function') {
                  ct = self.getResponseHeader('Content-Type') || '';
                }
              } catch (e) { /* opaque response */ }
              if (!pathHasM3u8(raw) && !isMpegUrl(ct)) return;
              let text = '';
              try { text = String(self.responseText || ''); } catch (e) { return; }
              relay(raw, text.slice(0, MAX_BYTES));
            } catch (e) { /* ignore */ }
          });
        } catch (e) { /* ignore */ }
        return origSend.apply(this, arguments);
      };
    }
  } catch (e) { /* ignore */ }
})();
