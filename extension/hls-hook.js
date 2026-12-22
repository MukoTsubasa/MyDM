/* MyDM HLS body bridge (MAIN world, opt-in, bounded).
 *
 * This script runs in the page's own JS world so it can see the responses the
 * player actually consumed.  It only inspects successful .m3u8/mpegurl
 * responses, reads at most 128KB, relays only complete text that starts
 * with #EXTM3U (oversized/partial playlists are dropped, never sliced
 * into a misleading partial manifest) and stays well under the native
 * host's 256 KiB framed-JSON BYTE limit: sizes here are measured as
 * serialized JSON UTF-8 bytes, not JS characters (escaping/multibyte
 * text inflates several-fold), both when reading and before relaying.
 * Every hook is wrapped so a failure can never break the page.
 * Playlist text is never logged and is only relayed through the DOM event
 * consumed by content.js -> background -> app.
 */
(() => {
  'use strict';
  if (window.__mydm_hls_hook__) return;
  window.__mydm_hls_hook__ = true;

  const MAX_BYTES = 128 * 1024;
  const EVENT = 'mydm-hls-body';

  // Byte-accurate sizes: TextEncoder when available, exact fallback
  // counter otherwise (exact on JSON-serialized text).
  function utf8ByteLength(str) {
    try { return new TextEncoder().encode(str).length; } catch (e) {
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
  const pathHasManifest = (url) => {
    try {
      const u = new URL(url, location.href);
      return /\.(?:m3u8|mpd)(?:\/)?(?:[?#]|$)/i.test(u.pathname);
    } catch (e) { return false; }
  };
  // Manifest suffixes/types mirror classify.js defaults (manifest_exts
  // ['m3u8','mpd'], manifest_types ['mpegurl','dash+xml']). This MAIN-world
  // hook cannot read the worker's policy snapshot; tests/classify.test.js
  // fails if the defaults drift. The worker still validates every body.
  const isManifestType = (ct) => /mpegurl|dash\+xml/i.test(String(ct || ''));

  // Classify by BODY prefix, regardless of URL extension or Content-Type.
  // HLS starts with #EXTM3U; DASH is XML whose root is <MPD (an optional XML
  // declaration and leading whitespace/BOM are skipped).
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

  function relay(rawUrl, body) {
    try {
      if (typeof body !== 'string') return;
      // Never relay a capped partial playlist: at/over the cap the text
      // may be truncated mid-playlist, so drop it instead of slicing.
      // Measured as serialized JSON bytes, so an oversize JSON event can
      // never leave this hook (escape-heavy text inflates several-fold).
      if (jsonUtf8ByteLength(body) >= MAX_BYTES) return;
      const text = body;
      const kind = manifestKind(text);
      if (!kind) return;
      let absolute = '';
      try { absolute = new URL(rawUrl, location.href).href; } catch (e) { absolute = String(rawUrl); }
      window.dispatchEvent(new CustomEvent(EVENT, {
        detail: JSON.stringify({ url: absolute, body: text, kind })
      }));
    } catch (e) { /* never break the page */ }
  }

  async function readCapped(response) {
    try {
      if (!response) return '';
      if (!response.body || typeof response.body.getReader !== 'function') {
        const text = String(await response.text());
        return utf8ByteLength(text) > MAX_BYTES ? '' : text;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let out = '';
      let total = 0;
      let truncated = false;
      try {
        for (;;) {
          const chunk = await reader.read();
          if (chunk.done) break;
          if (chunk.value) {
            total += chunk.value.byteLength;
            if (total > MAX_BYTES) {
              truncated = true;
              try { reader.cancel(); } catch (e) { /* ignore */ }
              break;
            }
            out += decoder.decode(chunk.value, { stream: true });
          }
        }
        if (!truncated) out += decoder.decode();
      } catch (e) {
        try { reader.cancel(); } catch (e2) { /* ignore */ }
        return '';
      }
      // Oversized responses are dropped whole, never relayed partial.
      return truncated ? '' : out;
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
              if (!pathHasManifest(raw) && !isManifestType(ct)) return;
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
              if (!pathHasManifest(raw) && !isManifestType(ct)) return;
              let text = '';
              try { text = String(self.responseText || ''); } catch (e) { return; }
              relay(raw, text);
            } catch (e) { /* ignore */ }
          });
        } catch (e) { /* ignore */ }
        return origSend.apply(this, arguments);
      };
    }
  } catch (e) { /* ignore */ }
})();
