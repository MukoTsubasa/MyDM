/* MyDM content script.
 *
 * Mirrors the IDM flow: watch <video>/<audio> elements and media requests,
 * place a small "Download this video" button over the video, and when clicked
 * ask the desktop app to show its "Download File Info" dialog.
 */
(() => {
  'use strict';
  if (window.__mydm_content__) return;
  window.__mydm_content__ = true;

  // Some players use ".mp4/?token=" (a slash before the query string).
  const MEDIA_EXT = /\.(mp4|webm|mkv|mov|avi|flv|m4v|mp3|m4a|wav|ogg|m3u8|mpd|ts)\/?(\?|#|$)/i;
  const JS_VIDEO_URL = /(?:video_alt_url2|video_alt_url|video_url|video_hd_url|download_url)\s*:\s*(['"])(https?:\/\/.*?)\1/gi;
  const STREAM_HINT = /(m3u8|mpd|manifest|playlist|master\.|\.ts(\?|#|$))(?:\/|$|[?#])/i;
  // Phase 6 candidate states: checking -> ready | unavailable. A finished
  // probe with an unknown (zero) size is ready; failed probes retry a bounded
  // number of times before the candidate is unavailable. The floating button
  // is only shown for ready candidates.
  const PROBE_MAX_ATTEMPTS = 3;
  const PROBE_RETRY_MS = 400;
  const candidates = new Map();          // url -> {url, title, mime, element, probeState}
  const buttons = new Map();             // element -> button DOM node
  const sizes = new Map();               // url -> byte count
  const streamMeta = new Map();          // url -> {label, size, kind}
  let probeTimer = 0;
  let probeRetryTimer = 0;
  const requestedMeta = new Set();
  let scanTimer = 0, renderTimer = 0, hidden = new WeakSet();
  let dragState = null;
  let streamActive = false;   // button only appears once media is playing/streamed
  let tipArmed = true, tipTimer = 0, tipHideTimer = 0;

  const hasRuntime = () => !!(window.chrome && chrome.runtime && chrome.runtime.sendMessage) ||
                           !!(window.browser && browser.runtime && browser.runtime.sendMessage);

  function sendMessage(message, callback) {
    if (window.browser && browser.runtime && browser.runtime.sendMessage) {
      browser.runtime.sendMessage(message).then((r) => callback && callback(r), () => callback && callback(null));
    } else if (window.chrome && chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime.sendMessage(message, (r) => callback && callback(r));
    } else if (callback) {
      callback(null);
    }
  }

  function guessMime(url) {
    if (/\.m3u8(\?|$)/i.test(url)) return 'application/vnd.apple.mpegurl';
    if (/\.mpd(\?|$)/i.test(url)) return 'application/dash+xml';
    if (/\.(webm|mkv|mov|avi|flv)(\?|$)/i.test(url)) return 'video/webm';
    if (/\.(mp3|m4a|wav|ogg)(\?|$)/i.test(url)) return 'audio/mpeg';
    return 'video/mp4';
  }

  function docTitle() {
    const og = document.querySelector('meta[property="og:title"]');
    let t = (og && og.content) || document.title || 'video';
    t = String(t).replace(/^\(\d+\)\s*/, '').replace(/[\r\n\t]+/g, ' ').trim();
    return t.slice(0, 120) || 'video';
  }

  function titleFor(el) {
    try {
      const holder = el.closest('article, [role="main"], .player, #player');
      const h = holder && holder.querySelector('h1, h2, [class*="title"]');
      if (h && h.textContent && h.textContent.trim()) return h.textContent.trim().slice(0, 120);
    } catch (e) { /* ignore */ }
    return docTitle();
  }

  function looksLikeMedia(url) {
    return MEDIA_EXT.test(url) || STREAM_HINT.test(url);
  }

  function addCandidate(rawUrl, title, mime, element) {
    try {
      if (!rawUrl || /^(blob:|data:|about:|javascript:)/i.test(rawUrl)) return;
      const u = new URL(rawUrl, location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
      if (!looksLikeMedia(u.href) && !(mime && /^(video|audio)\//.test(mime))) return;
      const key = u.href;
      const existing = candidates.get(key);
      if (existing) {
        if (element && !existing.element) existing.element = element;
        return;
      }
      candidates.set(key, { url: key, title: title || docTitle(),
                            mime: mime || guessMime(key), element: element || null,
                            probeState: sizes.has(key) ? 'ready' : 'checking',
                            probeAttempts: 0, probeInFlight: false,
                            metaAttempts: 0, metaInFlight: false,
                            metaFinished: false });
      scheduleRender();
    } catch (e) { /* invalid URL */ }
  }

  /* ---------------------------------------------------------------- */
  /* IDM-style floating button                                         */
  /* ---------------------------------------------------------------- */
  const CSS = `
    #mydm-style{display:none}
    .mydm-vbtn{position:fixed;z-index:2147483647;display:flex;align-items:center;gap:3px;
      height:20px;padding:0 2px 0 5px;font:11px Arial,Helvetica,sans-serif;color:#123;
      background:linear-gradient(#fff,#d8e2f0);border:1px solid #93a4bd;border-radius:2px;
      box-shadow:0 1px 3px rgba(0,0,0,.35);cursor:default;white-space:nowrap}
    .mydm-vbtn .mydm-play{color:#1fbb4f;font-size:11px;line-height:1}
    .mydm-vbtn .mydm-label{color:#045;cursor:pointer}
    .mydm-vbtn .mydm-mini{border:1px solid #9aabc0;background:#eef3fa;color:#456;
      font:10px Arial;padding:0 3px;line-height:14px;height:15px;cursor:pointer;border-radius:2px}
    .mydm-vbtn .mydm-mini:hover{background:#fff}
    .mydm-vbtn .mydm-caret{font-size:9px;padding:0 2px}
    .mydm-tip{position:fixed;z-index:2147483647;background:#fff;border:1px solid #99a;
      color:#111;font:11px Arial;padding:5px 8px;border-radius:3px;box-shadow:0 2px 6px rgba(0,0,0,.3);
      pointer-events:none;display:none;max-width:280px;white-space:pre-line}
    .mydm-dd{position:fixed;z-index:2147483647;min-width:300px;max-width:420px;
      max-width:calc(100vw - 16px);max-height:calc(100vh - 16px);overflow-y:auto;
      background:#f5f6f8;border:1px solid #8899aa;border-radius:3px;box-shadow:0 3px 12px rgba(0,0,0,.45);
      font:11px Arial,Helvetica,sans-serif;color:#123;display:none;padding:3px}
    .mydm-dd .mydm-all{padding:4px 7px;cursor:pointer;border-bottom:1px solid #ccd4de}
    .mydm-dd .mydm-all:hover{background:#dce8f6}
    .mydm-dd .mydm-item{padding:4px 7px;cursor:pointer;display:flex;gap:6px}
    .mydm-dd .mydm-item:hover{background:#dce8f6}
    .mydm-dd .mydm-item span:first-child{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .mydm-dd .mydm-item span:last-child{color:#456}
    #mydm-toast{position:fixed;right:16px;bottom:16px;z-index:2147483647;padding:11px 15px;
      background:#3ddc84;color:#0b2a19;font:600 13px system-ui,sans-serif;border-radius:9px;
      box-shadow:0 8px 24px rgba(0,0,0,.5);opacity:0;transition:opacity .2s;pointer-events:none}
  `;

  function ensureStyle() {
    if (document.getElementById('mydm-style')) return;
    const style = document.createElement('style');
    style.id = 'mydm-style';
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  function isReadyCandidate(candidate) {
    return !!candidate && candidate.probeState === 'ready';
  }

  function bestCandidate(element) {
    let list = Array.from(candidates.values());
    if (element) {
      const owned = list.filter((c) => c.element === element);
      if (owned.length) list = owned;
    }
    const direct = list.filter((c) => /\.m3u8$|\.mpd$/i.test(c.url.split('?')[0]) === false);
    return direct.find(isReadyCandidate) || direct[0] ||
           list.find(isReadyCandidate) || list[0];
  }

  function candidateForUrl(url) {
    if (!url) return null;
    if (candidates.has(url)) return candidates.get(url);
    try {
      const key = new URL(String(url), location.href).href;
      return candidates.get(key) || null;
    } catch (e) { return null; }
  }

  function candidateButtonLabel(candidate) {
    if (!candidate) return 'Download this video';
    const meta = streamMeta.get(candidate.url);
    const kind = (meta && meta.label)
      ? `${meta.label}${meta.kind ? ` (${meta.kind})` : ''}`
      : fileKind(candidate.url, candidate.mime);
    const size = sizes.get(candidate.url);
    return `Download ${kind}${size ? ', ' + formatBytes(size) : ''}`;
  }

  function updateButtonLabel(btn, candidate) {
    try {
      const label = btn && btn.querySelector ? btn.querySelector('.mydm-label') : null;
      if (label) {
        const text = candidateButtonLabel(candidate);
        if (label.textContent !== text) label.textContent = text;
      }
    } catch (e) { /* ignore */ }
  }

  function scheduleProbeRetry() {
    if (probeRetryTimer) return;
    probeRetryTimer = setTimeout(() => {
      probeRetryTimer = 0;
      probeSizes();
    }, PROBE_RETRY_MS);
  }

  function refreshCandidateViews() {
    render();
    const tooltip = document.querySelector('.mydm-tip');
    if (tooltip && tooltip._element && tooltip.style.display === 'block') {
      displayTooltip(null, tooltip._element);
    }
    const dd = document.querySelector('.mydm-dd');
    if (dd && dd._element) renderDropdown(dd._element, buttons.get(dd._element));
  }

  function ensureButton(element) {
    ensureStyle();
    let btn = buttons.get(element);
    if (btn && document.contains(btn)) return btn;
    btn = document.createElement('div');
    btn.className = 'mydm-vbtn';
    btn.innerHTML =
      '<span class="mydm-play">▶</span>' +
      '<span class="mydm-label">Download this video</span>' +
      '<button class="mydm-mini mydm-caret" title="Captured streams">▾</button>' +
      '<button class="mydm-mini mydm-info" title="Download options">i</button>' +
      '<button class="mydm-mini mydm-close" title="Hide">×</button>';
    (document.body || document.documentElement).appendChild(btn);
    btn.querySelector('.mydm-label').addEventListener('click', () => {
      if (btn._moved) { btn._moved = false; return; }
      primaryDownload(element, btn);
    });
    btn.querySelector('.mydm-play').addEventListener('click', () => {
      if (btn._moved) { btn._moved = false; return; }
      primaryDownload(element, btn);
    });
    btn.querySelector('.mydm-info').addEventListener('click', () => showInfo(element));
    btn.querySelector('.mydm-caret').addEventListener('click', (e) => {
      e.stopPropagation();
      toggleDropdown(element, btn);
    });
    btn.addEventListener('mousedown', (e) => {
      if (e.target.closest('.mydm-mini')) return;
      const rect = btn.getBoundingClientRect();
      dragState = { btn, sx: e.clientX, sy: e.clientY,
                    left: rect.left, top: rect.top, moved: false };
      e.preventDefault();
    });
    btn.querySelector('.mydm-close').addEventListener('click', (e) => {
      e.stopPropagation();
      hidden.add(element);
      btn.style.display = 'none';
      hideDropdown();
    });
    btn.addEventListener('mouseenter', () => {
      if (!tipArmed) return;
      clearTimeout(tipTimer);
      tipTimer = setTimeout(() => displayTooltip(btn, element), 400);
    });
    btn.addEventListener('mouseleave', () => {
      clearTimeout(tipTimer);
      hideTooltip();
      tipArmed = true;   // only re-arm after leaving and hovering again
    });
    btn._dropdown = null;
    buttons.set(element, btn);
    return btn;
  }

  function positionButton(element, btn) {
    if (!btn) return;
    if (btn._candidate && !isReadyCandidate(btn._candidate)) {
      btn.style.display = 'none';
      return;
    }
    if (btn._pinned) return;
    if (!element || !element.isConnected) return;
    const rect = element.getBoundingClientRect();
    if (rect.width < 40 || rect.height < 30) { btn.style.display = 'none'; return; }
    if (hidden.has(element)) { btn.style.display = 'none'; return; }
    btn.style.display = 'flex';
    btn.style.top = Math.max(0, Math.round(rect.top - 22)) + 'px';
    btn.style.left = Math.max(0, Math.round(rect.right - 172)) + 'px';
  }

  function scheduleRender() {
    if (renderTimer) return;
    renderTimer = setTimeout(() => {
      renderTimer = 0;
      render();
    }, 120);
    clearTimeout(probeTimer);
    probeTimer = setTimeout(probeSizes, 900);
  }

  function render() {
    if (!streamActive || !candidates.size) return;
    const media = Array.from(document.querySelectorAll('video,audio'));
    const targets = media.length ? media : [findPlayerElement()];
    targets.forEach((el) => {
      const candidate = bestCandidate(el);
      if (!candidate || hidden.has(el)) return;
      const existing = buttons.get(el);
      if (!isReadyCandidate(candidate)) {
        if (existing) existing.style.display = 'none';
        return;
      }
      const btn = ensureButton(el);
      btn._candidate = candidate;
      updateButtonLabel(btn, candidate);
      positionButton(el, btn);
    });
    // Remove buttons whose element disappeared.
    buttons.forEach((btn, el) => {
      if (!el.isConnected || !candidates.size) { btn.remove(); buttons.delete(el); }
    });
  }

  function repositionAll() {
    buttons.forEach((btn, el) => positionButton(el, btn));
  }

  function toast(message) {
    if (/could not connect to desktop app/i.test(message)) return;
    try {
      let el = document.getElementById('mydm-toast');
      if (!el) {
        el = document.createElement('div');
        el.id = 'mydm-toast';
        (document.body || document.documentElement).appendChild(el);
      }
      el.textContent = message;
      el.style.opacity = '1';
      clearTimeout(el.__timer);
      el.__timer = setTimeout(() => { el.style.opacity = '0'; }, 2800);
    } catch (e) { /* ignore */ }
  }

  function formatBytes(bytes) {
    if (!bytes || bytes < 0) return '?';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0, value = bytes;
    while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
    return `${i === 0 ? value.toFixed(0) : value.toFixed(2)} ${units[i]}`;
  }

  function shorten(text, max = 52) {
    const value = String(text || 'Untitled');
    return value.length > max ? value.slice(0, max - 3) + '...' : value;
  }

  function fileKind(url, mime) {
    if (/\.m3u8(\?|$)/i.test(url) || /mpegurl/i.test(mime || '')) return 'M3U8';
    if (/\.mpd(\?|$)/i.test(url) || /dash/i.test(mime || '')) return 'MPD';
    const ext = (url.split('?')[0].match(/\.(mp4|webm|mkv|mov|mp3|m4a|flac|ogg)(\/|$)/i) || [])[1];
    return (ext || (mime || '').replace(/^video\//i, '') || 'media').toUpperCase();
  }

  function requestStreamMeta() {
    if (!hasRuntime()) return;
    Array.from(candidates.values())
      .filter((candidate) => /\.(m3u8|mpd)(?:[?#]|$)/i.test(candidate.url) ||
        /mpegurl|dash\+xml/i.test(candidate.mime || ''))
      .forEach((candidate) => {
        const url = candidate.url;
        if (candidate.metaFinished || candidate.metaInFlight ||
            candidate.metaAttempts >= PROBE_MAX_ATTEMPTS ||
            candidate.probeState === 'unavailable') return;
        candidate.metaInFlight = true;
        candidate.metaAttempts += 1;
        requestedMeta.add(url);
        sendMessage({ type: 'streamSizes', url, pageUrl: location.href }, (response) => {
          candidate.metaInFlight = false;
          requestedMeta.delete(url);
          if (!response || !response.ok || !Array.isArray(response.items)) {
            if (candidate.metaAttempts >= PROBE_MAX_ATTEMPTS) {
              candidate.metaFinished = true;
              if (candidate.probeState !== 'ready') candidate.probeState = 'unavailable';
            } else {
              candidate.probeState = 'checking';
              scheduleProbeRetry();
            }
            refreshCandidateViews();
            return;
          }
          candidate.metaFinished = true;
          const items = response.items;
          if (items.length) streamMeta.set(url, items[0]);
          items.forEach((item) => {
            if (!item.url) return;
            streamMeta.set(item.url, item);
            if (item.size > 0) sizes.set(item.url, item.size);
            const existing = candidateForUrl(item.url);
            if (existing && existing.probeState === 'checking') existing.probeState = 'ready';
          });
          if (items.length && items[0].size > 0) sizes.set(url, items[0].size);
          candidate.probeState = 'ready';
          refreshCandidateViews();
        });
      });
  }

  function probeSizes() {
    requestStreamMeta();
    const probeable = Array.from(candidates.values()).filter((candidate) =>
      !sizes.has(candidate.url) &&
      !/\.(m3u8|mpd)(?:[?#]|$)/i.test(candidate.url));
    const pending = probeable.filter((candidate) =>
      (candidate.probeState === 'checking' || candidate.probeState === 'ready') &&
      !candidate.probeInFlight && candidate.probeAttempts < PROBE_MAX_ATTEMPTS)
      .filter((candidate) => candidate.probeState === 'checking' ||
        !sizes.has(candidate.url));
    const urls = pending.map((candidate) => candidate.url);
    if (!urls.length) return;
    if (!hasRuntime()) {
      pending.forEach((candidate) => { candidate.probeState = 'unavailable'; });
      refreshCandidateViews();
      return;
    }
    pending.forEach((candidate) => {
      candidate.probeInFlight = true;
      candidate.probeAttempts += 1;
    });
    sendMessage({ type: 'probeSizes', urls }, (response) => {
      const sizesMap = (response && response.ok && response.sizes &&
        typeof response.sizes === 'object') ? response.sizes : null;
      pending.forEach((candidate) => {
        candidate.probeInFlight = false;
        if (candidate.probeState === 'unavailable') return;
        if (sizesMap && Object.prototype.hasOwnProperty.call(sizesMap, candidate.url)) {
          const size = Number(sizesMap[candidate.url]);
          if (isFinite(size) && size > 0) sizes.set(candidate.url, Math.round(size));
          // A finished probe with an unknown (zero) size still counts ready.
          candidate.probeState = 'ready';
        } else if (candidate.probeAttempts >= PROBE_MAX_ATTEMPTS) {
          if (candidate.probeState !== 'ready') candidate.probeState = 'unavailable';
        } else {
          scheduleProbeRetry();
        }
      });
      refreshCandidateViews();
    });
  }

  function tooltipText(element) {
    const list = Array.from(candidates.values());
    const owned = element ? list.filter((c) => c.element === element) : [];
    const items = owned.length ? owned : list;
    const first = items[0];
    if (!first) return 'Download this video with MyDM';
    const header = 'Download this video with MyDM';
    if (items.length === 1) {
      const metaInfo = streamMeta.get(first.url);
      const kind = metaInfo ? `${metaInfo.label} (${metaInfo.kind})` : fileKind(first.url, first.mime);
      const size = sizes.get(first.url);
      return `${header}\n${shorten(first.title, 44)}\n${kind}${size ? ', ' + formatBytes(size) : ''}`;
    }
    const kinds = {};
    items.forEach((c) => {
      const k = fileKind(c.url, c.mime);
      kinds[k] = (kinds[k] || 0) + 1;
    });
    const summary = Object.entries(kinds).map(([k, n]) => `${n} ${k} file${n > 1 ? 's' : ''}`).join(', ');
    return `${header}\n(${summary})`;
  }

  function displayTooltip(btn, element) {
    tipArmed = false;
    clearTimeout(tipHideTimer);
    let tip = document.querySelector('.mydm-tip');
    if (!tip) {
      tip = document.createElement('div');
      tip.className = 'mydm-tip';
      (document.body || document.documentElement).appendChild(tip);
    }
    tip.textContent = tooltipText(element);
    tip._element = element;
    const rect = (btn || buttons.get(element)).getBoundingClientRect();
    tip.style.display = 'block';
    tip.style.left = Math.max(0, Math.round(rect.left)) + 'px';
    const top = Math.round(rect.top - tip.offsetHeight - 5);
    tip.style.top = Math.max(0, top) + 'px';
    tipHideTimer = setTimeout(hideTooltip, 4000);
  }

  function hideTooltip() {
    clearTimeout(tipHideTimer);
    const tip = document.querySelector('.mydm-tip');
    if (tip) tip.style.display = 'none';
  }

  function hideDropdown() {
    const dd = document.querySelector('.mydm-dd');
    if (dd) dd.style.display = 'none';
  }

  function toggleDropdown(element, btn) {
    let dd = document.querySelector('.mydm-dd');
    if (dd && dd.style.display === 'block' && dd._element === element) {
      hideDropdown();
      return;
    }
    renderDropdown(element, btn);
    dd = document.querySelector('.mydm-dd');
    if (!dd) return;
    dd._element = element;
    const rect = btn.getBoundingClientRect();
    dd.style.display = 'block';
    const maxLeft = Math.max(4, window.innerWidth - dd.offsetWidth - 8);
    const maxTop = Math.max(4, window.innerHeight - dd.offsetHeight - 8);
    dd.style.left = Math.min(Math.max(0, Math.round(rect.left)), maxLeft) + 'px';
    dd.style.top = Math.min(Math.round(rect.bottom + 3), maxTop) + 'px';
  }

  function renderDropdown(element, btn) {
    let dd = document.querySelector('.mydm-dd');
    if (!dd) {
      dd = document.createElement('div');
      dd.className = 'mydm-dd';
      (document.body || document.documentElement).appendChild(dd);
    }
    dd._element = element;
    dd.textContent = '';
    const list = Array.from(candidates.values());
    const all = document.createElement('div');
    all.className = 'mydm-all';
    all.textContent = 'Download all';
    all.addEventListener('click', () => {
      hideDropdown();
      sendMessage({ type: 'downloadAll', items: list.map((c) => ({
        url: c.url, title: c.title, mime: c.mime, pageUrl: location.href,
      })) }, () => toast(`Queued ${list.length} file(s)`));
    });
    dd.appendChild(all);
    list.slice(0, 20).forEach((candidate) => {
      const row = document.createElement('div');
      row.className = 'mydm-item';
      const name = document.createElement('span');
      const full = candidate.title || 'Untitled';
      name.textContent = shorten(full, 52);
      name.title = full;
      const meta = document.createElement('span');
      const metaInfo = streamMeta.get(candidate.url);
      const label = metaInfo ? `${metaInfo.label} · ${metaInfo.kind}` : fileKind(candidate.url, candidate.mime);
      meta.textContent = `${label}${
        sizes.get(candidate.url) ? ', ' + formatBytes(sizes.get(candidate.url)) : ''}`;
      row.appendChild(name);
      row.appendChild(meta);
      row.addEventListener('click', () => {
        hideDropdown();
        sendMessage({ type: 'showFileInfo', url: candidate.url, title: candidate.title,
                      mime: candidate.mime, pageUrl: location.href }, (resp) => {
          toast(resp && resp.ok ?
            (resp.download_persisted ? 'Address sent to MyDM' : 'Opened Download File Info') :
            'App offline');
        });
      });
      dd.appendChild(row);
    });
  }

  function showInfo(element) {
    const btn = buttons.get(element);
    const candidate = (btn && btn._candidate) || bestCandidate(element);
    if (!candidate) return;
    if (!hasRuntime()) { toast('Extension bridge unavailable'); return; }
    sendMessage({
      type: 'showFileInfo',
      url: candidate.url,
      title: candidate.title,
      mime: candidate.mime,
      pageUrl: location.href
    }, (resp) => {
      toast(resp && resp.ok ?
        (resp.download_persisted ? 'Address sent to MyDM' : 'Opened Download File Info') :
        'App offline — start MyDM');
    });
  }

  function primaryDownload(element, btn) {
    const list = Array.from(candidates.values());
    const owned = list.filter((candidate) => candidate.element === element);
    if ((owned.length ? owned : list).length > 1) {
      toggleDropdown(element, btn);
    } else {
      showInfo(element);
    }
  }

  /* ---------------------------------------------------------------- */
  /* JS player detection (Kaltura / JW / video.js)                     */
  /* ---------------------------------------------------------------- */
  function findPlayerElement() {
    const selectors = ['#kt_player', '.kt-player', '#player', '.player',
                       '.video-holder', '.player-wrap', '.fp-player',
                       'video', 'audio'];
    for (const selector of selectors) {
      try {
        const el = document.querySelector(selector);
        if (el && el.getBoundingClientRect().width > 100) return el;
      } catch (e) { /* ignore */ }
    }
    return document.body || document.documentElement;
  }

  function scanScripts() {
    let text = '';
    try {
      text = Array.from(document.scripts).map((s) => s.textContent || '').join('\n');
    } catch (e) { /* ignore */ }
    const player = findPlayerElement();
    // Player configs put media URLs in quoted strings (video_url, sources,
    // file, src, ...).  Rather than hard-code every player's schema, inspect
    // every quoted HTTP URL in inline scripts and keep the media-looking ones.
    const quoted = /(['"])(https?:\/\/[^'"\s]+)\1/g;
    let match, count = 0;
    JS_VIDEO_URL.lastIndex = 0;
    while ((match = JS_VIDEO_URL.exec(text)) && count < 150) {
      const url = match[2].replace(/\\\//g, '/').replace(/\\u0026/g, '&').replace(/&amp;/g, '&');
      addCandidate(url, docTitle(), guessMime(url), player);
      count++;
    }
    while ((match = quoted.exec(text)) && count < 150) {
      const url = match[2].replace(/\\\//g, '/').replace(/\\u0026/g, '&').replace(/&amp;/g, '&');
      if (!looksLikeMedia(url)) continue;
      addCandidate(url, docTitle(), guessMime(url), player);
      count++;
    }
  }

  /* ---------------------------------------------------------------- */
  /* media element detection                                           */
  /* ---------------------------------------------------------------- */
  function scan(root) {
    // IDM only lists the stream actually playing: media URLs come from the
    // <video> element and network sniffing, not from all quality variants
    // declared in the page scripts.  A quality switch adds the new URL here.
    const scope = root || document;
    let media = [];
    try {
      media = Array.prototype.slice.call(scope.querySelectorAll('video,audio,source'));
    } catch (e) { /* ignore */ }
    if (scope.tagName && /^(VIDEO|AUDIO|SOURCE)$/i.test(scope.tagName)) media.push(scope);
    media.forEach((el) => {
      try {
        const url = el.currentSrc || el.src || '';
        if (url && !/^blob:/i.test(url)) {
          const owner = el.tagName === 'SOURCE' ? (el.parentElement || el) : el;
          addCandidate(url, titleFor(owner), owner.tagName, owner);
        }
        if (el.tagName !== 'SOURCE' && (el.readyState >= 2 || !el.paused)) {
          streamActive = true;
        }
        if (!el.__mydmBound && el.tagName !== 'SOURCE') {
          el.__mydmBound = true;
          ['loadedmetadata', 'canplay', 'play', 'playing', 'emptied'].forEach((evt) => {
            el.addEventListener(evt, () => {
              if (evt === 'play' || evt === 'playing') streamActive = true;
              const u = el.currentSrc || el.src;
              if (u && !/^blob:/i.test(u)) addCandidate(u, titleFor(el), el.tagName, el);
              scheduleRender();
            }, true);
          });
        }
      } catch (e) { /* ignore */ }
    });
  }

  function requestScan() {
    if (scanTimer) return;
    scanTimer = setTimeout(() => { scanTimer = 0; scan(document); }, 200);
  }

  try {
    const observer = new MutationObserver((mutations) => {
      let hit = false;
      for (const m of mutations) {
        if (m.type === 'attributes' && m.target && /^(VIDEO|AUDIO|SOURCE)$/i.test(m.target.tagName)) hit = true;
        (m.addedNodes || []).forEach((node) => {
          if (node.nodeType === 1) {
            if (/^(VIDEO|AUDIO|SOURCE)$/i.test(node.tagName) ||
                (node.querySelector && node.querySelector('video,audio,source'))) hit = true;
          }
        });
      }
      if (hit) requestScan();
    });
    observer.observe(document.documentElement || document, {
      childList: true, subtree: true,
      attributes: true, attributeFilter: ['src', 'data-src', 'currentSrc']
    });
  } catch (e) { /* ignore */ }

  /* Watch network requests for manifests/direct media (HLS, DASH, MP4). */
  try {
    const origFetch = window.fetch;
    if (typeof origFetch === 'function') {
      window.fetch = function (input) {
        try {
          const u = typeof input === 'string' ? input : (input && input.url);
          if (u && looksLikeMedia(u)) addCandidate(u, docTitle());
        } catch (e) { /* ignore */ }
        return origFetch.apply(this, arguments);
      };
    }
    const origOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      try { if (url && looksLikeMedia(url)) addCandidate(url, docTitle()); } catch (e) { /* ignore */ }
      return origOpen.apply(this, arguments);
    };
  } catch (e) { /* ignore */ }

  // Background webRequest sniffing can hand us media URLs that never appear
  // in the DOM (MSE/blob players, XHR-delivered manifests).
  try {
    const runtime = (window.browser && browser.runtime) ||
                    (window.chrome && chrome.runtime) || null;
    if (runtime && runtime.onMessage) {
      runtime.onMessage.addListener((message) => {
        if (message && message.type === 'mediaDetected' && message.url) {
          streamActive = true;   // a real network media stream was observed
          addCandidate(message.url, message.title || docTitle(),
                       message.contentType || guessMime(message.url), findPlayerElement());
          // The background only reports successful media responses, so the
          // candidate is already known available; observed size metadata
          // updates its label immediately.
          const defined = candidateForUrl(message.url);
          if (defined) {
            if (message.size > 0) sizes.set(defined.url, message.size);
            defined.probeState = 'ready';
          }
          scheduleRender();
        }
      });
    }
  } catch (e) { /* ignore */ }

  document.addEventListener('mousemove', (event) => {
    if (!dragState) return;
    const dx = event.clientX - dragState.sx;
    const dy = event.clientY - dragState.sy;
    if (Math.abs(dx) + Math.abs(dy) > 3) dragState.moved = true;
    dragState.btn.style.left = Math.max(0, Math.round(dragState.left + dx)) + 'px';
    dragState.btn.style.top = Math.max(0, Math.round(dragState.top + dy)) + 'px';
    dragState.btn._pinned = true;
  });
  document.addEventListener('mouseup', () => {
    if (!dragState) return;
    dragState.btn._moved = dragState.moved;
    dragState = null;
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('.mydm-dd') && !event.target.closest('.mydm-vbtn')) {
      hideDropdown();
    }
  });

  window.addEventListener('scroll', repositionAll, true);
  window.addEventListener('resize', repositionAll);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => { scan(document); }, { once: true });
  } else {
    scan(document);
  }
  setInterval(() => { scan(document); repositionAll(); }, 2000);
})();
