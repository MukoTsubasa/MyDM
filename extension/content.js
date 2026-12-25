/* MyDM content script.
 *
 * Watches <video>/<audio> elements, media responses and player scripts,
 * places a small "Download this video" button over the video, and relays
 * captured media to the background worker.  The floating button / dark
 * overlays keep the existing look; detection is gated by the persisted
 * detectMedia preference and all caches are bounded.
 */
(() => {
  'use strict';
  if (window.__mydm_content__) return;
  window.__mydm_content__ = true;

  // Classification (media / manifest / segment extensions, MIME types and
  // stream-hint patterns) lives in one shared module configured by the
  // desktop policy snapshot; see classify.js.
  const Classify = (typeof MyDMClassify !== 'undefined' && MyDMClassify) ? MyDMClassify : null;
  const JS_VIDEO_URL = /(?:video_alt_url2|video_alt_url|video_url|video_hd_url|download_url)\s*:\s*(['"])(https?:\/\/.*?)\1/gi;
  const CANDIDATE_CAP = 200;

  const candidates = new Map();          // url -> {url, title, mime, element, segment}
  const originKeys = new Map();          // originUrl -> candidate key (one entry per video)
  const buttons = new Map();             // element -> button DOM node
  const SIZE_KINDS = ['EXACT', 'AVERAGE', 'PEAK', 'UNKNOWN'];
  // Phase 6: each candidate moves checking -> ready or unavailable. The
  // floating button is only shown for ready candidates; a finished probe with
  // an unknown (zero) size is still ready. Failed probes retry a bounded
  // number of times before the candidate becomes unavailable.
  const PROBE_MAX_ATTEMPTS = 3;
  const PROBE_RETRY_MS = 400;
  const sizeInfo = new Map();            // url -> {size: positive bytes, kind: SIZE_KINDS}
  const streamMeta = new Map();          // media item url -> {label, kind, ...}
  let probeTimer = 0;
  let probeRetryTimer = 0;
  const requestedMeta = new Set();
  let scanTimer = 0, renderTimer = 0, scanInterval = 0, hidden = new WeakSet();
  const pendingInfo = new Set();         // candidate urls with an in-flight File Info request
  let scriptsScanned = false;
  let dragState = null;
  let streamActive = false;              // button only appears once media is playing/streamed
  let tipArmed = true, tipTimer = 0, tipHideTimer = 0;
  let detectEnabled = true;              // refreshed from chrome.storage.local
  let activeMedia = null;                // { element, key, src, fileKey }
  let lastPageHref = location.href;
  let mediaSeq = 0;
  const mediaKeys = new WeakMap();       // element -> stable key

  const hasRuntime = () => !!(window.chrome && chrome.runtime && chrome.runtime.sendMessage) ||
                           !!(window.browser && browser.runtime && browser.runtime.sendMessage);

  function storageApi() {
    if (window.chrome && chrome.storage && chrome.storage.local) return chrome.storage.local;
    if (window.browser && browser.storage && browser.storage.local) return browser.storage.local;
    return null;
  }

  function applyClassifyConfig(config) {
    try {
      if (Classify && config && typeof config === 'object') Classify.configure(config);
    } catch (e) { /* keep the built-in defaults */ }
  }

  function onStorageChanged(changes, area) {
    if (area && area !== 'local') return;
    if (!changes) return;
    if (changes.classifyConfig) applyClassifyConfig(changes.classifyConfig.newValue);
    if (!changes.detectMedia) return;
    detectEnabled = changes.detectMedia.newValue !== false;
    if (detectEnabled) startDetection(); else stopDetection();
  }

  function watchPreference() {
    try {
      const store = storageApi();
      if (store) {
        store.get({ detectMedia: true, classifyConfig: null }, (state) => {
          if (state && state.classifyConfig) applyClassifyConfig(state.classifyConfig);
          detectEnabled = !state || state.detectMedia !== false;
          if (detectEnabled) startDetection(); else stopDetection();
        });
      }
      const runtime = (window.browser && browser.storage) ||
                      (window.chrome && chrome.storage);
      if (runtime && runtime.onChanged && runtime.onChanged.addListener) {
        runtime.onChanged.addListener(onStorageChanged);
      }
    } catch (e) { /* detection stays enabled if storage is unavailable */ }
  }

  function sendMessage(message, callback) {
    if (window.browser && browser.runtime && browser.runtime.sendMessage) {
      browser.runtime.sendMessage(message).then(
        (r) => callback && callback(r), () => callback && callback(null));
    } else if (window.chrome && chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime.sendMessage(message, (r) => callback && callback(r));
    } else if (callback) {
      callback(null);
    }
  }

  function guessMime(url) {
    const ext = Classify ? Classify.extensionOf(url, location.href) : '';
    if (Classify && Classify.isManifestUrl(url, location.href)) {
      return ext === 'mpd' ? 'application/dash+xml' : 'application/vnd.apple.mpegurl';
    }
    if (/^(webm|mkv|mov|avi|flv|m4v)$/.test(ext)) return 'video/webm';
    if (/^(mp3|m4a|aac|wav|ogg|opus)$/.test(ext)) return 'audio/mpeg';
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
    if (Classify) return Classify.looksLikeMedia(url, '', location.href);
    return false;
  }

  function isMediaMime(mime) {
    if (Classify) return Classify.isMediaMime(mime);
    return /^(video|audio)\//i.test(String(mime || ''));
  }

  function isDocumentMime(mime) {
    if (Classify) return Classify.isDocumentMime(mime);
    return /^(text\/html|application\/xhtml|application\/json|text\/plain|application\/xml)/i
      .test(String(mime || '').trim());
  }

  function isSegmentUrl(url) {
    try {
      const u = new URL(url, location.href);
      if (Classify) return Classify.isSegment(u.href);
      return /\.(ts|m4s|seg|ismt|cmfv|cmfa|cmft|vtt)(\?|#|$)/i.test(u.pathname);
    } catch (e) {
      return Classify ? Classify.isSegment(String(url)) : false;
    }
  }

  function isManifestUrl(url) {
    return Classify ? Classify.isManifestUrl(url, location.href)
                    : /\.(m3u8|mpd)(\?|#|$)/i.test(String(url));
  }

  function isManifestMime(mime) {
    return Classify ? Classify.isManifestMime(mime)
                    : /mpegurl|dash\+xml/i.test(String(mime || ''));
  }

  /* A playlist can be extensionless (for example a URL under /playlist/ or
   * /manifest/); its playlist MIME is then the only signal.  Both probing
   * and size labels/fields must treat such candidates as manifests. */
  function isManifestCandidate(candidate) {
    if (!candidate) return false;
    return isManifestUrl(candidate.url) || isManifestMime(candidate.mime);
  }

  // A candidate is keyed by its durable URL; an observed final URL is only an
  // alias so the same video is never listed twice.
  function candidateKeyFor(url) {
    if (!url) return '';
    if (candidates.has(url)) return url;
    const alias = originKeys.get(url);
    return alias && candidates.has(alias) ? alias : '';
  }

  /* ---------------------------------------------------------------- */
  /* active media tracking (IDM-style)                                 */
  /* ---------------------------------------------------------------- */
  function mediaElementKey(el) {
    if (!el) return '';
    let key = mediaKeys.get(el);
    if (!key) { key = 'm' + (++mediaSeq); mediaKeys.set(el, key); }
    return key;
  }

  function qualityLabel(url) {
    let path = String(url || '');
    try { path = new URL(path, location.href).pathname; } catch (e) { /* keep text */ }
    let m = /(?:^|[^0-9])(\d{3,4})p(?:[^0-9]|$)/i.exec(path);
    if (m) return m[1] + 'p';
    m = /(?:^|[^0-9])(\d{3,4})x(\d{3,4})(?:[^0-9]|$)/.exec(path);
    return m ? m[2] + 'p' : '';
  }

  // Quality variants of one file share this key; other files in the same CDN
  // directory do not.  A file host can keep many files side by side under one
  // /storage/media directory, so the directory alone is not an identity: keep
  // the quality-stripped file stem as well.
  function mediaFileKey(url) {
    try {
      const u = new URL(String(url || ''), location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return '';
      const QUALITY = /(?:\d{3,4}p|\d{3,4}x\d{3,4}|\d{3,4}kbps)/gi;
      const path = u.pathname.replace(/\/+$/, '');
      const slash = path.lastIndexOf('/');
      const rawDir = slash >= 0 ? path.slice(0, slash) : '';
      const rawName = slash >= 0 ? path.slice(slash + 1) : path;
      const dir = rawDir.replace(QUALITY, '').replace(/\/+/g, '/').replace(/\/+$/, '');
      const stem = rawName.replace(QUALITY, '').replace(/\.[a-z0-9]{1,5}$/i, '');
      return u.origin + dir + '|' + stem;
    } catch (e) { return ''; }
  }

  function mediaArea(el) {
    try {
      const r = el.getBoundingClientRect();
      return Math.max(0, r.width) * Math.max(0, r.height);
    } catch (e) { return 0; }
  }

  // A video can expose its current stream only through a <source> child (some
  // players create <video><source src=...></video> before playback).
  // currentSrc/src on the parent stay empty until the resource is selected.
  function mediaSourceOf(el) {
    if (!el) return '';
    const direct = el.currentSrc || el.src || '';
    if (direct) return direct;
    try {
      const source = el.querySelector && el.querySelector('source[src]');
      if (source) return source.src || source.getAttribute('src') || '';
    } catch (e) { /* ignore */ }
    return '';
  }

  // Pick the element the user is actually watching: a playing one, video
  // before audio, largest and unmuted first.  With nothing playing only a
  // single media element is unambiguous; several paused ones are not.
  function playingMediaElement() {
    let list = [];
    try { list = Array.prototype.slice.call(document.querySelectorAll('video,audio')); }
    catch (e) { /* ignore */ }
    list = list.filter((el) => el && mediaSourceOf(el));
    if (!list.length) return null;
    const playing = list.filter((el) => !el.paused && !el.ended && el.readyState >= 2);
    const pool = playing.length ? playing : (list.length === 1 ? list : []);
    if (!pool.length) return null;
    pool.sort((a, b) => {
      const av = a.tagName === 'VIDEO' ? 1 : 0, bv = b.tagName === 'VIDEO' ? 1 : 0;
      if (av !== bv) return bv - av;
      const am = a.muted ? 1 : 0, bm = b.muted ? 1 : 0;
      if (am !== bm) return am - bm;
      return mediaArea(b) - mediaArea(a);
    });
    return pool[0];
  }

  function belongsToActiveMedia(url, element) {
    if (!activeMedia) return false;
    const fileKey = mediaFileKey(url);
    if (activeMedia.fileKey && fileKey) return activeMedia.fileKey === fileKey;
    if (element && element === activeMedia.element && url === activeMedia.src) return true;
    // Blob/MSE sources have no comparable file key: while the active element
    // is the one playing, its network streams are the only ones accepted.
    return !element;
  }

  function pruneCandidatesForActiveMedia() {
    if (!activeMedia) return;
    for (const [key, candidate] of Array.from(candidates.entries())) {
      const owned = candidate.element === activeMedia.element;
      const sameFile = activeMedia.fileKey && mediaFileKey(candidate.url) === activeMedia.fileKey;
      if (owned || sameFile) continue;
      candidates.delete(key);
      for (const [alias, target] of originKeys) if (target === key) originKeys.delete(alias);
    }
  }

  function refreshActiveMedia(force) {
    const el = playingMediaElement();
    const src = el ? mediaSourceOf(el) : '';
    const key = el ? mediaElementKey(el) : '';
    const fileKey = src ? mediaFileKey(src) : '';
    const prev = activeMedia;
    if (!force && prev && prev.key === key && prev.src === src) return prev;
    const sameElement = !!(prev && prev.element === el);
    activeMedia = el ? {
      element: el,
      key,
      src,
      fileKey: fileKey || (sameElement ? prev.fileKey : '')
    } : null;
    if (prev && (!activeMedia || !sameElement)) pruneCandidatesForActiveMedia();
    if (hasRuntime()) {
      sendMessage({
        type: 'activeMedia',
        url: activeMedia ? src : '',
        elementKey: key,
        reset: !activeMedia,
        pageUrl: location.href
      });
    }
    return activeMedia;
  }

  function resetForNavigation() {
    candidates.clear();
    originKeys.clear();
    sizeInfo.clear();
    streamMeta.clear();
    requestedMeta.clear();
    pendingInfo.clear();
    clearTimeout(probeRetryTimer); probeRetryTimer = 0;
    activeMedia = null;
    clearButtons();
    if (hasRuntime()) {
      sendMessage({
        type: 'activeMedia', url: '', elementKey: '', reset: true,
        pageUrl: location.href
      });
    }
  }

  function watchNavigation() {
    try {
      const wrap = (name) => {
        const original = history[name];
        if (typeof original !== 'function') return;
        history[name] = function () {
          const result = original.apply(this, arguments);
          try {
            if (location.href !== lastPageHref) { lastPageHref = location.href; resetForNavigation(); }
          } catch (e) { /* ignore */ }
          return result;
        };
      };
      wrap('pushState');
      wrap('replaceState');
      const onNav = () => {
        if (location.href === lastPageHref) return;
        lastPageHref = location.href;
        resetForNavigation();
      };
      window.addEventListener('popstate', onNav);
      window.addEventListener('hashchange', onNav);
    } catch (e) { /* ignore */ }
  }

  function addCandidate(rawUrl, title, mime, element, originUrl, filename) {
    if (!detectEnabled) return;
    try {
      if (!rawUrl || /^(blob:|data:|about:|javascript:)/i.test(rawUrl)) return;
      if (mime && isDocumentMime(mime)) return;
      const u = new URL(rawUrl, location.href);
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
      if (!looksLikeMedia(u.href) &&
          !(mime && (isMediaMime(mime) || isManifestMime(mime)))) return;
      const key = u.href;
      // Once a playing file is known, only its streams are captured: other
      // files (background/ad players) are ignored.  With no active media the
      // legacy behaviour is kept, so pages where detection fails still work.
      const active = activeMedia || refreshActiveMedia();
      if (active) {
        if (!belongsToActiveMedia(key, element)) return;
        if (!active.fileKey) active.fileKey = mediaFileKey(key);
      }
      // When the watcher supplies an origin, that pre-redirect URL is the
      // durable key; the observed final URL is only a hint/alias.
      const durableKey = originUrl || key;
      const existingKey = candidateKeyFor(key) || candidateKeyFor(durableKey);
      const existing = existingKey ? candidates.get(existingKey) : null;
      if (existing) {
        if (originUrl) originKeys.set(originUrl, existingKey);
        if (key !== existingKey) {
          originKeys.set(key, existingKey);
          existing.finalUrl = key; // signed target is a hint, not the row
        }
        if (element && !existing.element) existing.element = element;
        if (filename && !existing.filename) existing.filename = filename;
        // A later observation may carry the real playlist MIME for an
        // extensionless URL first guessed as direct media; upgrade the
        // stored MIME so manifest gating (probing/sizes) applies.
        if (mime && isManifestMime(mime) && !isManifestMime(existing.mime)) {
          existing.mime = mime;
        }
        return;
      }
      candidates.set(durableKey, {
        url: durableKey,
        originUrl: originUrl || durableKey,
        finalUrl: originUrl && originUrl !== key ? key : '',
        title: title || docTitle(),
        filename: filename || '',
        mime: mime || guessMime(durableKey),
        element: element || null,
        segment: isSegmentUrl(durableKey),
        probeState: (typeof sizeInfo !== 'undefined' && sizeInfo &&
                     sizeInfo.has(durableKey)) ? 'ready' : 'checking',
        probeAttempts: 0,
        probeInFlight: false,
        metaAttempts: 0,
        metaInFlight: false
      });
      if (key !== durableKey) originKeys.set(key, durableKey);
      if (candidates.size > CANDIDATE_CAP) {
        const oldest = candidates.keys().next().value;
        candidates.delete(oldest);
        for (const [alias, target] of originKeys)
          if (target === oldest) originKeys.delete(alias);
      }
      scheduleRender();
    } catch (e) { /* invalid URL */ }
  }

  /* ---------------------------------------------------------------- */
  /* IDM-style floating button                                         */
  /* ---------------------------------------------------------------- */
  const CSS = `
    .mydm-vbtn,.mydm-tip,.mydm-dd,#mydm-toast{box-sizing:border-box}
    .mydm-vbtn{position:fixed;z-index:2147483647;display:flex;align-items:center;gap:3px;
      height:20px;padding:0 2px 0 5px;margin:0;font:11px Arial,Helvetica,sans-serif;color:#123;
      background:linear-gradient(#fff,#d8e2f0);border:1px solid #93a4bd;border-radius:2px;
      box-shadow:0 1px 3px rgba(0,0,0,.35);cursor:default;white-space:nowrap;
      flex-wrap:nowrap;line-height:1;overflow:visible;pointer-events:auto;text-align:left}
    .mydm-vbtn *{box-sizing:border-box;float:none;text-transform:none;letter-spacing:normal}
    .mydm-vbtn .mydm-play{color:#1fbb4f;font-size:11px;line-height:1;flex:0 0 auto;display:inline-block}
    .mydm-vbtn .mydm-label{color:#045;cursor:pointer;flex:0 0 auto;display:inline-block;white-space:nowrap}
    .mydm-vbtn .mydm-mini{border:1px solid #9aabc0;background:#eef3fa;color:#456;
      font:10px/1 Arial,Helvetica,sans-serif;margin:0;padding:0 3px;min-width:0;width:auto;
      min-height:0;height:15px;max-height:15px;vertical-align:middle;display:inline-flex;
      align-items:center;justify-content:center;flex:0 0 auto;cursor:pointer;border-radius:2px;
      box-shadow:none;text-shadow:none}
    .mydm-vbtn .mydm-mini:hover{background:#fff}
    .mydm-vbtn .mydm-caret{font-size:9px;padding:0 2px}
    .mydm-tip{position:fixed;z-index:2147483647;background:#fff;border:1px solid #99a;
      color:#111;font:11px/1.35 Arial,Helvetica,sans-serif;padding:5px 8px;border-radius:3px;
      box-shadow:0 2px 6px rgba(0,0,0,.3);pointer-events:none;display:none;max-width:280px;
      white-space:pre-line}
    .mydm-dd{position:fixed;z-index:2147483647;min-width:300px;max-width:420px;
      max-width:calc(100vw - 16px);max-height:calc(100vh - 16px);overflow-y:auto;
      background:#f5f6f8;border:1px solid #8899aa;border-radius:3px;box-shadow:0 3px 12px rgba(0,0,0,.45);
      font:11px/1.35 Arial,Helvetica,sans-serif;color:#123;display:none;padding:3px;pointer-events:auto}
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

  // The whole overlay lives in one isolated shadow root attached to a
  // zero-size fixed host. Page CSS (button resets, box-sizing, margins,
  // display rules) cannot reach the floating bar's parts, so its span/button
  // children keep their arrangement on arbitrary sites. The host uses only
  // inline !important geometry properties, so generic element rules cannot
  // move it either.
  let uiHost = null, uiRoot = null;

  function uiRootNode() {
    if (uiRoot && uiHost && uiHost.isConnected) return uiRoot;
    ensureStyle();
    return uiRoot;
  }

  function uiQuery(selector) {
    try {
      return uiRoot && uiRoot.querySelector ? uiRoot.querySelector(selector) : null;
    } catch (e) { return null; }
  }

  function ensureStyle() {
    if (uiRoot && uiHost && uiHost.isConnected) return uiRoot;
    uiHost = document.createElement('div');
    uiHost.id = 'mydm-ui-host';
    uiHost.setAttribute('style',
      'all:initial!important;position:fixed!important;top:0!important;left:0!important;' +
      'width:0!important;height:0!important;min-width:0!important;min-height:0!important;' +
      'max-width:none!important;max-height:none!important;margin:0!important;padding:0!important;' +
      'border:0!important;overflow:visible!important;z-index:2147483647!important;' +
      'pointer-events:none!important;display:block!important;transform:none!important;' +
      'opacity:1!important;visibility:visible!important');
    (document.body || document.documentElement).appendChild(uiHost);
    try { uiRoot = uiHost.attachShadow({ mode: 'open' }); }
    catch (e) { uiRoot = uiHost; }
    const style = document.createElement('style');
    style.id = 'mydm-style';
    style.textContent = CSS;
    uiRoot.appendChild(style);
    return uiRoot;
  }

  function isReadyCandidate(candidate) {
    return !!candidate && candidate.probeState === 'ready';
  }

  function bestCandidate(element) {
    let list = Array.from(candidates.values());
    if (element) {
      const owned = list.filter((c) => c.element === element);
      if (owned.length) {
        const direct = owned.find((c) => !isManifestCandidate(c) && !c.segment);
        const readyDirect = owned.find((c) => !isManifestCandidate(c) && !c.segment &&
                                             isReadyCandidate(c));
        if (readyDirect) return readyDirect;
        if (direct) return direct;
        // A segment is only offered when the player is actually streaming it.
        if (streamActive) {
          return owned.find((c) => !isManifestCandidate(c) && isReadyCandidate(c)) ||
                 owned.find((c) => !isManifestCandidate(c)) || owned[0];
        }
      }
    }
    const standalone = list.filter((c) => !isManifestCandidate(c) && !c.segment);
    return standalone.find(isReadyCandidate) || standalone[0] ||
           list.find((c) => !isManifestCandidate(c)) || null;
  }

  function candidateName(candidate) {
    if (!candidate) return 'Untitled';
    return String(candidate.filename || candidate.title || 'Untitled');
  }

  function candidateForUrl(url) {
    if (!url) return null;
    return candidates.get(url) || candidates.get(candidateKeyFor(url)) || null;
  }

  function buttonLabel(candidate) {
    if (!candidate) return 'Download this video';
    const kind = mediaLabel(candidate);
    const size = sizeLabel(candidate.url);
    return `Download ${kind}${size ? ', ' + size : ''}`;
  }

  function updateButtonLabel(btn, candidate) {
    try {
      const label = btn && btn.querySelector ? btn.querySelector('.mydm-label') : null;
      if (label) {
        const text = buttonLabel(candidate);
        if (label.textContent !== text) label.textContent = text;
      }
    } catch (e) { /* ignore */ }
  }

  function scheduleProbeRetry() {
    if (probeRetryTimer || !detectEnabled) return;
    probeRetryTimer = setTimeout(() => {
      probeRetryTimer = 0;
      probeSizes();
    }, PROBE_RETRY_MS);
  }

  function refreshCandidateViews() {
    render();
    const tooltip = uiQuery('.mydm-tip');
    if (tooltip && tooltip._element && tooltip.style.display === 'block') {
      displayTooltip(null, tooltip._element);
    }
    const dd = uiQuery('.mydm-dd');
    if (dd && dd._element) renderDropdown(dd._element, buttons.get(dd._element));
  }

  let resizeObserver = null;
  function observeResize(element) {
    if (!element || typeof ResizeObserver === 'undefined') return;
    try {
      if (!resizeObserver) resizeObserver = new ResizeObserver(() => repositionAll());
      resizeObserver.observe(element);
    } catch (e) { /* optional */ }
  }
  function unobserveResize(element) {
    if (!element || !resizeObserver) return;
    try { resizeObserver.unobserve(element); } catch (e) { /* ignore */ }
  }

  function ensureButton(element) {
    const root = uiRootNode();
    let btn = buttons.get(element);
    if (btn && btn.isConnected) return btn;
    btn = document.createElement('div');
    btn.className = 'mydm-vbtn';
    btn.innerHTML =
      '<span class="mydm-play">▶</span>' +
      '<span class="mydm-label">Download this video</span>' +
      '<button class="mydm-mini mydm-caret" title="Captured streams" aria-expanded="false">▾</button>' +
      '<button class="mydm-mini mydm-info" title="Download options">i</button>' +
      '<button class="mydm-mini mydm-close" title="Hide">×</button>';
    root.appendChild(btn);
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
      tipArmed = true;
    });
    btn._dropdown = null;
    buttons.set(element, btn);
    observeResize(element);
    return btn;
  }

  // The bar is anchored by its measured width (not a guessed 172px), stays
  // inside the viewport, and follows the media element's own resizes.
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
    const width = Math.max(1, Math.round(btn.getBoundingClientRect().width || 0));
    const vw = Math.max(0, window.innerWidth || document.documentElement.clientWidth || 0);
    const vh = Math.max(0, window.innerHeight || document.documentElement.clientHeight || 0);
    let left = rect.right - width;
    if (vw > 0) left = Math.min(left, vw - width - 4);
    left = Math.max(4, left);
    let top = rect.top - 22;
    if (top < 4) top = Math.max(4, Math.min(rect.top + 4, vh - 24));
    if (vh > 0) top = Math.min(top, Math.max(4, vh - 24));
    btn.style.left = Math.round(left) + 'px';
    btn.style.top = Math.round(top) + 'px';
  }

  function unpinAll() {
    buttons.forEach((btn, el) => {
      if (!btn) return;
      btn._pinned = false;
      positionButton(el, btn);
    });
  }

  function clearButtons() {
    buttons.forEach((btn, el) => {
      if (btn) btn.remove();
      unobserveResize(el);
    });
    buttons.clear();
    hideDropdown();
    hideTooltip();
  }

  function scheduleRender() {
    if (!detectEnabled) return;
    if (renderTimer) return;
    renderTimer = setTimeout(() => {
      renderTimer = 0;
      render();
    }, 120);
    clearTimeout(probeTimer);
    probeTimer = setTimeout(probeSizes, 900);
  }

  /* Candidates belonging to one file: owned by the element, or the same
   * resource in another form (durable pre-redirect URL, signed final URL,
   * quality variant in the same media directory). Unrelated players (ads,
   * background slots) have a different file key and are never mixed into
   * the active video's capture list. */
  function sameCaptureFile(candidate, best) {
    if (!candidate || !best) return false;
    const urls = [candidate.url, candidate.finalUrl, candidate.originUrl]
      .filter(Boolean);
    const bestUrls = [best.url, best.finalUrl, best.originUrl].filter(Boolean);
    if (urls.some((u) => bestUrls.indexOf(u) >= 0)) return true;
    const fk = mediaFileKey(best.url) || mediaFileKey(best.finalUrl || '');
    return !!(fk && mediaFileKey(candidate.url) === fk);
  }

  function candidatesFor(element) {
    const btn = buttons.get(element);
    const best = (btn && btn._candidate) || bestCandidate(element);
    const list = Array.from(candidates.values());
    if (!best) return list;
    return list.filter((c) => c.element === element || c === best ||
                              sameCaptureFile(c, best));
  }

  function render() {
    if (!detectEnabled || !streamActive || !candidates.size) return;
    // One button, on the video actually playing. Buttons on every ad slot
    // (all offering the same first candidate) mislead the user into
    // capturing the wrong stream.
    const active = refreshActiveMedia();
    let targets;
    if (active && active.element) {
      targets = [active.element];
    } else {
      const media = Array.from(document.querySelectorAll('video,audio'));
      targets = media.length ? media : [findPlayerElement()];
    }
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
    buttons.forEach((btn, el) => {
      if (!el.isConnected || !candidates.size || targets.indexOf(el) < 0) {
        btn.remove(); buttons.delete(el); unobserveResize(el);
      }
    });
  }

  function repositionAll() {
    if (!detectEnabled) return;
    buttons.forEach((btn, el) => positionButton(el, btn));
  }

  function toast(message) {
    if (/could not connect to desktop app/i.test(message)) return;
    try {
      let el = uiQuery('#mydm-toast');
      if (!el) {
        el = document.createElement('div');
        el.id = 'mydm-toast';
        uiRootNode().appendChild(el);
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

  /* Size handling mirrors the Python StreamSize rules: only a positive byte
   * count is a known size, and its kind is preserved end to end:
   *   EXACT   measured (direct-media probe)
   *   AVERAGE manifest AVERAGE-BANDWIDTH estimate
   *   PEAK    manifest BANDWIDTH (peak) estimate
   *   UNKNOWN sized but unclassified (or unknown)
   * A manifest URL is never assigned a rendition's payload size, and
   * segments are never presented as complete files. */
  function positiveSize(value) {
    const n = Number(value);
    if (typeof value !== 'number' && typeof value !== 'string') return 0;
    return isFinite(n) && n > 0 ? Math.round(n) : 0;
  }

  function normalizeSizeKind(kind) {
    const k = String(kind || '').trim().toUpperCase();
    return SIZE_KINDS.indexOf(k) >= 0 ? k : 'UNKNOWN';
  }

  function setSize(url, size, kind) {
    if (!url || isSegmentUrl(url)) return;
    const bytes = positiveSize(size);
    if (!bytes) return;
    sizeInfo.set(url, { size: bytes, kind: normalizeSizeKind(kind) });
    // Metadata for a candidate already discovered means it is available.
    const candidate = candidates.get(url) || candidates.get(candidateKeyFor(url));
    if (candidate && candidate.probeState === 'checking' && !isManifestCandidate(candidate)) {
      candidate.probeState = 'ready';
    }
  }

  function sizeEntry(url) {
    if (!url || isSegmentUrl(url)) return null;
    // Manifest candidates (suffix or playlist MIME, extensionless included)
    // are playlists, not complete media files: never expose a byte count as
    // their fileSize or size label.
    if (isManifestCandidate(candidates.get(url))) return null;
    return sizeInfo.get(url) || null;
  }

  function sizeLabel(url) {
    const entry = sizeEntry(url);
    if (!entry) return '';
    const text = formatBytes(entry.size);
    if (entry.kind === 'AVERAGE') return `~${text} (average)`;
    if (entry.kind === 'PEAK') return `~${text} (peak)`;
    if (entry.kind === 'UNKNOWN') return text + ' (size type unknown)';
    return text;
  }

  function sizeFields(url) {
    const entry = sizeEntry(url);
    if (!entry) return {};
    return { fileSize: entry.size, sizeKind: entry.kind };
  }

  function bulkSizeFields(url) {
    const entry = sizeEntry(url);
    if (!entry) return {};
    return { size: entry.size, fileSize: entry.size, sizeKind: entry.kind };
  }

  function mediaLabel(candidate) {
    const meta = streamMeta.get(candidate.url);
    const base = (meta && meta.label) ? String(meta.label) : fileKind(candidate.url, candidate.mime);
    const metaKind = (meta && meta.kind) ? String(meta.kind) : '';
    // A size kind (AVERAGE/PEAK/...) is shown through sizeLabel(), not as a
    // stream label; any other kind is the rendition tag carried by the host.
    const tag = metaKind && SIZE_KINDS.indexOf(metaKind.toUpperCase()) < 0 ? ' \u00b7 ' + metaKind : '';
    return base + tag;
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
    if (!detectEnabled || !hasRuntime()) return;
    Array.from(candidates.values())
      .filter((candidate) => isManifestCandidate(candidate))
      .forEach((candidate) => {
        const manifestUrl = candidate.url;
        if (candidate.metaFinished || candidate.metaInFlight ||
            candidate.metaAttempts >= PROBE_MAX_ATTEMPTS ||
            candidate.probeState === 'unavailable') return;
        candidate.metaInFlight = true;
        candidate.metaAttempts += 1;
        requestedMeta.add(manifestUrl);
        sendMessage({ type: 'streamSizes', url: manifestUrl, pageUrl: location.href }, (response) => {
          candidate.metaInFlight = false;
          requestedMeta.delete(manifestUrl);
          if (!response || !response.ok || !Array.isArray(response.items)) {
            if (candidate.metaAttempts >= PROBE_MAX_ATTEMPTS) {
              candidate.metaFinished = true;
              if (candidate.probeState !== 'ready') candidate.probeState = 'unavailable';
            } else {
              candidate.probeState = 'checking';
              scheduleProbeRetry();
            }
            if (candidate.probeState === 'unavailable' && candidate.element) {
              const btn = buttons.get(candidate.element);
              if (btn) btn.style.display = 'none';
            }
            refreshCandidateViews();
            return;
          }
          candidate.metaFinished = true;
          const items = response.items;
          items.forEach((item) => {
            if (!item || !item.url) return;
            let resolvedUrl;
            try {
              const resolved = new URL(String(item.url), manifestUrl);
              if (resolved.protocol !== 'http:' && resolved.protocol !== 'https:') return;
              resolvedUrl = resolved.href;
            } catch (e) { return; }
            // The requested manifest is a playlist, not the media itself.
            // If the host echoes it as an item (e.g. a single media playlist),
            // keep no rendition metadata or size for it so the manifest URL
            // is never offered with another payload's byte count. Resolved
            // (normalised) comparison also catches relative echoes.
            if (resolvedUrl === manifestUrl) return;
            streamMeta.set(resolvedUrl, item);
            setSize(resolvedUrl, item.size, item.kind);
          });
          candidate.probeState = 'ready';
          refreshCandidateViews();
        });
      });
  }

  /* Keep probing discovered direct media as-is: only real media candidates
   * are probed (never manifests or segments).  A manifest is recognised by
   * URL suffix OR playlist MIME, so an extensionless mpegurl/dash+xml
   * candidate is not probed and cannot be mislabeled with a playlist byte
   * count as a complete media size.  The probed byte count is the direct
   * object's Content-Length; the host may refine the kind through
   * response.sizeKinds, otherwise EXACT is assumed for a direct probe. */
  function probeSizes() {
    if (!detectEnabled) return;
    requestStreamMeta();
    const probeable = Array.from(candidates.values())
      .filter((candidate) => !sizeInfo.has(candidate.url) &&
        !isManifestCandidate(candidate) && !isSegmentUrl(candidate.url));
    const pending = probeable.filter((candidate) =>
      (candidate.probeState === 'checking' || candidate.probeState === 'ready') &&
      !candidate.probeInFlight && candidate.probeAttempts < PROBE_MAX_ATTEMPTS);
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
      const sizes = (response && response.ok && response.sizes &&
        typeof response.sizes === 'object') ? response.sizes : null;
      const kinds = (response && response.sizeKinds &&
        typeof response.sizeKinds === 'object') ? response.sizeKinds : {};
      pending.forEach((candidate) => {
        candidate.probeInFlight = false;
        if (candidate.probeState === 'unavailable') return;
        if (sizes && Object.prototype.hasOwnProperty.call(sizes, candidate.url)) {
          const raw = sizes[candidate.url];
          if (positiveSize(raw) > 0) {
            setSize(candidate.url, raw, kinds[candidate.url] || 'EXACT');
          }
          // The probe finished. A zero/unknown size is still a finished,
          // ready candidate (the label simply omits the size).
          candidate.probeState = 'ready';
        } else if (candidate.probeAttempts >= PROBE_MAX_ATTEMPTS) {
          // An observed-ready candidate stays ready; only an unproven one
          // becomes unavailable after the bounded retries.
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
      const kind = mediaLabel(first);
      const size = sizeLabel(first.url);
      return `${header}\n${shorten(candidateName(first), 44)}\n${kind}${size ? ', ' + size : ''}`;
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
    let tip = uiQuery('.mydm-tip');
    if (!tip) {
      tip = document.createElement('div');
      tip.className = 'mydm-tip';
      uiRootNode().appendChild(tip);
    }
    tip.textContent = tooltipText(element);
    tip._element = element;
    const rect = (btn || buttons.get(element)).getBoundingClientRect();
    tip.style.display = 'block';
    const vw = window.innerWidth || document.documentElement.clientWidth || 0;
    let left = Math.max(0, Math.round(rect.left));
    if (vw > 0) left = Math.min(left, Math.max(4, vw - tip.offsetWidth - 8));
    tip.style.left = left + 'px';
    const top = Math.round(rect.top - tip.offsetHeight - 5);
    tip.style.top = Math.max(0, top) + 'px';
    tipHideTimer = setTimeout(hideTooltip, 4000);
  }

  function hideTooltip() {
    clearTimeout(tipHideTimer);
    const tip = uiQuery('.mydm-tip');
    if (tip) tip.style.display = 'none';
  }

  function hideDropdown() {
    const dd = uiQuery('.mydm-dd');
    if (dd) dd.style.display = 'none';
    try {
      if (uiRoot && uiRoot.querySelectorAll) {
        uiRoot.querySelectorAll('.mydm-caret').forEach((c) => c.setAttribute('aria-expanded', 'false'));
      }
    } catch (e) { /* ignore */ }
  }

  function showDropdown(element, btn) {
    renderDropdown(element, btn);
    const dd = uiQuery('.mydm-dd');
    if (!dd) return;
    dd._element = element;
    const rect = btn.getBoundingClientRect();
    dd.style.display = 'block';
    const maxLeft = Math.max(4, window.innerWidth - dd.offsetWidth - 8);
    const maxTop = Math.max(4, window.innerHeight - dd.offsetHeight - 8);
    dd.style.left = Math.min(Math.max(0, Math.round(rect.left)), maxLeft) + 'px';
    dd.style.top = Math.min(Math.round(rect.bottom + 3), maxTop) + 'px';
    const caret = btn && btn.querySelector ? btn.querySelector('.mydm-caret') : null;
    if (caret) caret.setAttribute('aria-expanded', 'true');
  }

  function toggleDropdown(element, btn) {
    const dd = uiQuery('.mydm-dd');
    if (dd && dd.style.display === 'block' && dd._element === element) {
      hideDropdown();
      return;
    }
    showDropdown(element, btn);
  }

  function renderDropdown(element, btn) {
    let dd = uiQuery('.mydm-dd');
    if (!dd) {
      dd = document.createElement('div');
      dd.className = 'mydm-dd';
      uiRootNode().appendChild(dd);
    }
    dd._element = element;
    dd.textContent = '';
    // Segments and manifests are not standalone files: route them through
    // manual capture as well, but keep the primary button on real media.
    // Only this element's file is listed: unrelated detected media (ad
    // slots, background players) must not be offered as this video.
    const list = candidatesFor(element);
    const all = document.createElement('div');
    all.className = 'mydm-all';
    all.textContent = 'Add all detected media';
    all.addEventListener('click', () => {
      hideDropdown();
      const items = list.map((c) => Object.assign({
        url: c.url, title: c.title, filename: c.filename || '',
        mime: c.mime, pageUrl: location.href
      }, bulkSizeFields(c.url)));
      sendMessage({ type: 'downloadAll', items }, (resp) => {
        toast(resp && resp.ok ?
          `MyDM host accepted ${resp.count != null ? resp.count : items.length} file(s)` :
          'MyDM host did not accept the request');
      });
    });
    dd.appendChild(all);
    list.slice(0, 20).forEach((candidate) => {
      const row = document.createElement('div');
      row.className = 'mydm-item';
      const name = document.createElement('span');
      const full = candidateName(candidate);
      name.textContent = shorten(full, 52);
      name.title = full;
      const meta = document.createElement('span');
      const label = mediaLabel(candidate);
      const size = sizeLabel(candidate.url);
      meta.textContent = `${label}${size ? ', ' + size : ''}`;
      row.appendChild(name);
      row.appendChild(meta);
      row.addEventListener('click', () => {
        hideDropdown();
        sendMessage(Object.assign({
          type: 'showFileInfo', url: candidate.url, title: candidate.title,
          filename: candidate.filename || undefined,
          mime: candidate.mime, pageUrl: location.href
        }, sizeFields(candidate.url)), (resp) => {
          toast(resp && resp.ok ?
            'Request accepted by MyDM host' :
            'MyDM host did not accept the request');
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
    // Single-flight per candidate: double clicks and overlapping sources
    // (play icon + label) never send the same File Info request twice; the
    // worker/native side additionally dedupes by URL on repeated presses.
    if (pendingInfo.has(candidate.url)) return;
    pendingInfo.add(candidate.url);
    sendMessage(Object.assign({
      type: 'showFileInfo',
      url: candidate.url,
      title: candidate.title,
      filename: candidate.filename || undefined,
      mime: candidate.mime,
      pageUrl: location.href
    }, sizeFields(candidate.url)), (resp) => {
      pendingInfo.delete(candidate.url);
      toast(resp && resp.ok ?
        'Request accepted by MyDM host' :
        'MyDM host did not accept the request');
    });
  }

  function primaryDownload(element, btn) {
    const list = candidatesFor(element);
    if (list.length > 1) {
      // Multiple captured files: Download reveals the capture list, and a
      // second press must not hide it again (never an invisible download).
      showDropdown(element, btn);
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
    if (!detectEnabled) return;
    let text = '';
    try {
      text = Array.from(document.scripts).map((s) => s.textContent || '').join('\n');
    } catch (e) { /* ignore */ }
    const player = findPlayerElement();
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
    if (!detectEnabled) return;
    refreshActiveMedia();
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
          // Pass a real MIME guess (or the <source type>) so extensionless
          // playlist candidates are classified by MIME; a tag name such as
          // "VIDEO" is not a MIME type and defeated that classification.
          const mime = el.tagName === 'SOURCE'
            ? (el.getAttribute && el.getAttribute('type')) || guessMime(url)
            : guessMime(url);
          addCandidate(url, titleFor(owner), mime, owner);
        }
        if (el.tagName !== 'SOURCE' && (el.readyState >= 2 || !el.paused)) {
          streamActive = true;
        }
        if (!el.__mydmBound && el.tagName !== 'SOURCE') {
          el.__mydmBound = true;
          ['loadedmetadata', 'canplay', 'play', 'playing', 'emptied'].forEach((evt) => {
            el.addEventListener(evt, () => {
              if (!detectEnabled) return;
              if (evt === 'play' || evt === 'playing') streamActive = true;
              // A source/quality switch changes currentSrc on the same
              // element: keep the file's earlier qualities, add the new one.
              refreshActiveMedia(true);
              const u = el.currentSrc || el.src;
              if (u && !/^blob:/i.test(u)) addCandidate(u, titleFor(el), guessMime(u), el);
              scheduleRender();
            }, true);
          });
        }
      } catch (e) { /* ignore */ }
    });
  }

  function requestScan() {
    if (!detectEnabled || scanTimer) return;
    scanTimer = setTimeout(() => { scanTimer = 0; scan(document); }, 200);
  }

  function startDetection() {
    if (!scriptsScanned) { scriptsScanned = true; scanScripts(); }
    if (scanInterval) return;
    scan(document);
    scanInterval = setInterval(() => { scan(document); repositionAll(); }, 2000);
  }

  function stopDetection() {
    clearInterval(scanInterval); scanInterval = 0;
    clearTimeout(scanTimer); scanTimer = 0;
    clearTimeout(renderTimer); renderTimer = 0;
    clearTimeout(probeTimer); probeTimer = 0;
    clearTimeout(probeRetryTimer); probeRetryTimer = 0;
    candidates.clear();
    sizeInfo.clear();
    streamMeta.clear();
    requestedMeta.clear();
    pendingInfo.clear();
    activeMedia = null;
    streamActive = false;
    clearButtons();
  }

  try {
    const observer = new MutationObserver((mutations) => {
      if (!detectEnabled) return;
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

  /* Watch network requests. Candidates are added only after a successful
   * response; no page-world response body is read here. */
  try {
    const origFetch = window.fetch;
    if (typeof origFetch === 'function') {
      window.fetch = function (input) {
        const promise = origFetch.apply(this, arguments);
        try {
          const u = typeof input === 'string' ? input : (input && input.url);
          if (u && looksLikeMedia(u)) {
            Promise.resolve(promise).then((res) => {
              if (!res || !res.ok) return;
              const ct = (res.headers && typeof res.headers.get === 'function') ?
                res.headers.get('content-type') : '';
              addCandidate(u, docTitle(), ct || guessMime(u));
            }).catch(() => {});
          }
        } catch (e) { /* ignore */ }
        return promise;
      };
    }
    const XHR = window.XMLHttpRequest;
    if (XHR && XHR.prototype) {
      const origOpen = XHR.prototype.open;
      const origSend = XHR.prototype.send;
      XHR.prototype.open = function (method, url) {
        try {
          this.__mydmMeta = { method: String(method || 'GET').toUpperCase(), url: String(url || '') };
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
              const u = self.responseURL || meta.url;
              if (u && looksLikeMedia(u)) {
                let ct = '';
                try {
                  if (typeof self.getResponseHeader === 'function') {
                    ct = self.getResponseHeader('content-type') || '';
                  }
                } catch (e) { /* opaque response */ }
                addCandidate(u, docTitle(), ct || guessMime(u));
              }
            } catch (e) { /* ignore */ }
          });
        } catch (e) { /* ignore */ }
        return origSend.apply(this, arguments);
      };
    }
  } catch (e) { /* ignore */ }

  // Background webRequest sniffing can hand us media URLs that never appear
  // in the DOM (MSE/blob players, XHR-delivered manifests).
  try {
    const runtime = (window.browser && browser.runtime) ||
                    (window.chrome && chrome.runtime) || null;
    if (runtime && runtime.onMessage) {
      runtime.onMessage.addListener((message) => {
        if (message && message.type === 'mediaDetected' && message.url) {
          if (!detectEnabled) return;
          const active = refreshActiveMedia();
          // A stream from another file is background/ad media, not part of
          // the capture list.  With no active media keep legacy detection.
          if (active && !belongsToActiveMedia(message.url, null)) return;
          streamActive = true;
          const durable = message.originUrl || message.url;
          addCandidate(message.url, message.title || docTitle(),
                       message.contentType || guessMime(message.url),
                       null, durable, message.filename || '');
          // Carry the observed response metadata the worker already has:
          // the browser's real GET size (Content-Length/Content-Range) and
          // the Content-Disposition filename, instead of discarding the size
          // and re-probing anonymously later.
          const key = candidateKeyFor(message.url) || candidateKeyFor(durable) || durable;
          const defined = candidates.get(key);
          if (defined && message.filename && !defined.filename) defined.filename = message.filename;
          if (message.size) setSize(key, message.size, message.sizeKind || 'EXACT');
          // The worker only reports mediaDetected after a successful media
          // response, so this candidate is already known available.
          if (defined) defined.probeState = 'ready';
          scheduleRender();
        }
      });
    }
  } catch (e) { /* ignore */ }

  // MAIN-world manifest hook -> isolated world -> background. detail is a JSON
  // string; only small #EXTM3U/<MPD bodies are relayed, and never logged here.
  try {
    window.addEventListener('mydm-hls-body', (event) => {
      try {
        const detail = JSON.parse(event.detail);
        if (!detail || !detail.url || typeof detail.body !== 'string') return;
        sendMessage({ type: 'hlsBody', tabId: 0, url: detail.url, body: detail.body });
      } catch (e) { /* ignore malformed events */ }
    });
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
    // Clicks inside the shadow root are retargeted to the host on the way
    // out, so use the composed path to tell overlay clicks from page clicks.
    const path = (typeof event.composedPath === 'function') ? event.composedPath() : [];
    let inside = path.some((node) => node && node.classList &&
      (node.classList.contains('mydm-dd') || node.classList.contains('mydm-vbtn')));
    if (!inside && event.target && event.target.closest) {
      inside = !!event.target.closest('.mydm-dd, .mydm-vbtn');
    }
    if (!inside) hideDropdown();
  });

  window.addEventListener('scroll', repositionAll, true);
  // A window resize invalidates a dragged position: drop the pin and
  // re-anchor to the media element (also catches zoom / DPI changes).
  window.addEventListener('resize', unpinAll);
  // SPA navigation (pushState/replaceState/popstate) starts a new capture
  // context: clear the old file's streams so nothing unrelated is enqueued.
  watchNavigation();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => { if (detectEnabled) scan(document); }, { once: true });
  }
  watchPreference();
  if (!storageApi()) startDetection(); // storage unavailable: keep default behaviour
})();
