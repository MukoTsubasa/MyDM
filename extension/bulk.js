/* Bulk picker: collect on user action, classify, let the user choose, then
 * send a bounded batch through the manual (unobserved) capture path. */

const CATEGORIES = ['Images', 'Video', 'Audio', 'Documents', 'Archives', 'Programs', 'Other'];
const BATCH_CAP = 200;
const RENDER_CAP = 1000;

let tabId = -1;
let tabUrl = '';
let tabTitle = '';
let items = [];
let selected = new Set();
const enabledCategories = new Set(CATEGORIES);
let reloadPending = false;

const $ = (id) => document.getElementById(id);

function showError(text) {
  const el = $('error');
  el.textContent = text || '';
  el.hidden = !text;
}

function formatBytes(bytes) {
  if (!bytes || bytes < 0) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0, v = bytes;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return (i === 0 ? v.toFixed(0) : v.toFixed(1)) + ' ' + units[i];
}

/* This function is serialised into the target tab by scripting.executeScript,
 * so it must be completely self-contained. `config` is the classification
 * snapshot from classify.js (media/segment/manifest extensions, noise path
 * words), passed as executeScript args; absent/empty lists keep the built-in
 * defaults below. */
function collectLinks(config) {
  const MAX = 10000;
  const out = [];
  const seen = new Map(); // href -> collected item (for late hint upgrades)
  const FALLBACK = {
    media: ['mp4', 'webm', 'mkv', 'mov', 'avi', 'flv', 'm4v', 'mp3', 'm4a', 'aac',
            'wav', 'ogg', 'opus', 'm3u8', 'mpd'],
    segment: ['ts', 'm4s', 'seg', 'ismt', 'cmfv', 'cmfa', 'cmft', 'vtt'],
    manifest: ['m3u8', 'mpd'],
    noise: ['api', 'ajax', 'rest', 'graphql', 'xhr', 'telemetry', 'analytics', 'beacon', 'pixel']
  };
  const esc = (text) => String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const alt = (list, fallback) => {
    const clean = (Array.isArray(list) ? list : [])
      .map((v) => String(v == null ? '' : v).trim().toLowerCase().replace(/^\.+/, ''))
      .filter(Boolean);
    return (clean.length ? clean : fallback).map(esc).join('|');
  };
  const cfg = (config && typeof config === 'object') ? config : {};
  const MEDIA = new RegExp('\\.(?:' + alt(cfg.media_exts, FALLBACK.media) + ')\\/?(?:[?#&]|$)', 'i');
  const SEG = new RegExp('\\.(?:' + alt(cfg.segment_exts, FALLBACK.segment) + ')(?:[?#]|$)', 'i');
  const MANIFEST = new RegExp('\\.(?:' + alt(cfg.manifest_exts, FALLBACK.manifest) + ')\\/?(?:[?#]|$)', 'i');
  const NOISE = new RegExp('(?:^|\\/)(?:' + alt(cfg.noise_paths, FALLBACK.noise) + ')(?:\\/|$)', 'i');
  const IGNORE_EXT = /\.(js|mjs|css|map|json|xml|woff2?|ttf|eot)(?:[?#]|$)/i;
  const IMAGE = /\.(jpe?g|png|gif|webp|svg|bmp|ico|avif)(?:[?#]|$)/i;
  const AUDIO = /\.(mp3|m4a|aac|wav|ogg|opus|flac)(?:[?#&]|$)/i;
  const DOC = /\.(pdf|docx?|xlsx?|pptx?|txt|rtf|epub|odt|ods|odp)(?:[?#]|$)/i;
  const ARCHIVE = /\.(zip|rar|7z|tar|gz|bz2|xz|iso)(?:[?#]|$)/i;
  const PROGRAM = /\.(exe|msi|dmg|apk|deb|rpm|msix|appx)(?:[?#]|$)/i;

  function extOf(url) {
    const m = String(url).split(/[?#]/)[0].match(/\.([a-z0-9]{1,10})$/i);
    return m ? m[1].toLowerCase() : '';
  }

  function classify(url, mime) {
    const ct = String(mime || '').toLowerCase();
    if (IMAGE.test(url) || ct.indexOf('image/') === 0) return ['Images', extOf(url) || 'img'];
    // Audio before the combined media list so audio extensions are not
    // labelled Video.
    if (AUDIO.test(url) || ct.indexOf('audio/') === 0) return ['Audio', extOf(url) || 'audio'];
    if (MEDIA.test(url) || ct.indexOf('video/') === 0 || /mpegurl|dash\+xml/.test(ct)) {
      return ['Video', extOf(url) || 'video'];
    }
    if (DOC.test(url)) return ['Documents', extOf(url)];
    if (ARCHIVE.test(url)) return ['Archives', extOf(url)];
    if (PROGRAM.test(url)) return ['Programs', extOf(url)];
    return ['Other', extOf(url) || 'link'];
  }

  function add(raw, source, mime, size) {
    if (!raw || out.length >= MAX) return;
    let u;
    try { u = new URL(String(raw), location.href); } catch (e) { return; }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
    const href = u.href;
    // A Resource Timing byte count is an observed page-load hint, not a
    // verified complete file size, so it is carried as kind UNKNOWN.
    const hint = Number(size);
    const knownHint = isFinite(hint) && hint > 0 ? Math.round(hint) : 0;
    if (seen.has(href)) {
      // DOM walks run before Resource Timing entries: upgrade the first
      // sighting with a later hint instead of dropping the byte count.
      const existing = seen.get(href);
      if (existing && !existing.size && knownHint) {
        existing.size = knownHint;
        existing.sizeKind = 'UNKNOWN';
      }
      return;
    }
    if (SEG.test(u.pathname)) return;
    if (NOISE.test(u.pathname)) return;
    // Keep ordinary web assets out unless they are real media/documents.
    if (IGNORE_EXT.test(u.pathname) && !MEDIA.test(u.pathname) && !AUDIO.test(u.pathname)) return;
    const info = classify(href, mime);
    const item = {
      url: href,
      category: info[0],
      ext: info[1],
      size: knownHint,
      sizeKind: knownHint ? 'UNKNOWN' : '',
      manifest: MANIFEST.test(href),
      source: source || 'link'
    };
    seen.set(href, item);
    out.push(item);
  }

  function backgroundUrls(css) {
    const re = /url\(\s*(['"]?)([^'")]+)\1\s*\)/gi;
    let m;
    while ((m = re.exec(css))) add(m[2], 'css', '');
  }

  function yieldSlice() {
    return new Promise((resolve) => setTimeout(resolve, 0));
  }

  async function walk() {
    let nodes = [];
    try {
      nodes = Array.from(document.querySelectorAll(
        'a[href],area[href],img,video,audio,source,track,embed,object,iframe,style,[style],[data-src],[data-href]'));
    } catch (e) { /* ignore */ }

    for (let i = 0; i < nodes.length; i++) {
      const el = nodes[i];
      try {
        if (el.href) add(el.href, el.tagName, '');
        if (el.src) add(el.src, el.tagName, '');
        if (el.poster) add(el.poster, el.tagName, '');
        if (el.data) add(el.data, el.tagName, '');
        const srcset = el.getAttribute && el.getAttribute('srcset');
        if (srcset) {
          String(srcset).split(',').forEach((part) => {
            add(part.trim().split(/\s+/)[0], 'srcset', '');
          });
        }
        if (el.tagName === 'STYLE') {
          backgroundUrls(el.textContent || '');
        } else if (el.hasAttribute && el.hasAttribute('style')) {
          backgroundUrls(el.getAttribute('style') || '');
        }
        if (out.length < MAX && i < 2000 &&
            /(bg|background|hero|thumb|cover)/i.test((el.className || '') + ' ' + (el.id || ''))) {
          try {
            const bg = getComputedStyle(el).backgroundImage || '';
            if (bg && bg !== 'none') backgroundUrls(bg);
          } catch (e) { /* ignore */ }
        }
      } catch (e) { /* ignore per element */ }
      if (i % 150 === 149) await yieldSlice();
    }

    try {
      const entries = performance.getEntriesByType('resource') || [];
      for (let i = 0; i < entries.length && out.length < MAX; i++) {
        add(entries[i].name, 'resource', '',
            entries[i].decodedBodySize || entries[i].encodedBodySize || 0);
        if (i % 150 === 149) await yieldSlice();
      }
    } catch (e) { /* ignore */ }

    return out;
  }

  return walk();
}

async function resolveTab() {
  const params = new URLSearchParams(location.search);
  const raw = Number(params.get('tabId'));
  if (Number.isFinite(raw) && raw >= 0) tabId = raw;
  try {
    if (tabId >= 0) {
      const tab = await chrome.tabs.get(tabId);
      tabUrl = tab.url || '';
      tabTitle = tab.title || '';
    } else {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      if (tab) { tabId = tab.id; tabUrl = tab.url || ''; tabTitle = tab.title || ''; }
    }
  } catch (e) { /* tab may have closed */ }
  $('source').textContent = tabUrl ? new URL(tabUrl).hostname : 'Current tab unavailable';
}

function filtered() {
  return items.filter((item) => enabledCategories.has(item.category));
}

function shortLabel(item) {
  try {
    const u = new URL(item.url);
    const tail = u.pathname.split('/').filter(Boolean).pop() || u.hostname;
    return tail.slice(0, 70);
  } catch (e) { return String(item.url).slice(0, 70); }
}

function renderCategories() {
  const host = $('categories');
  host.textContent = '';
  CATEGORIES.forEach((cat) => {
    const label = document.createElement('label');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = true;
    box.addEventListener('change', () => {
      if (box.checked) enabledCategories.add(cat); else enabledCategories.delete(cat);
      pruneSelection();
      renderList();
    });
    label.appendChild(box);
    label.appendChild(document.createTextNode(' ' + cat));
    host.appendChild(label);
  });
}

function pruneSelection() {
  const visible = new Set(filtered().map((i) => i.url));
  selected = new Set(Array.from(selected).filter((url) => visible.has(url)));
}

function renderList() {
  const list = $('list');
  list.textContent = '';
  const visible = filtered();
  $('summary').textContent = `Showing ${Math.min(visible.length, RENDER_CAP)} of ${visible.length} · ${selected.size} selected`;
  $('selectAll').checked = visible.length > 0 && visible.every((i) => selected.has(i.url));

  const fragment = document.createDocumentFragment();
  visible.slice(0, RENDER_CAP).forEach((item) => {
    const row = document.createElement('div');
    row.className = 'row';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = selected.has(item.url);
    box.addEventListener('change', () => {
      if (box.checked) selected.add(item.url); else selected.delete(item.url);
      $('summary').textContent = `Showing ${Math.min(visible.length, RENDER_CAP)} of ${visible.length} · ${selected.size} selected`;
    });
    const cat = document.createElement('span');
    cat.className = 'cat';
    cat.textContent = item.category;
    const name = document.createElement('span');
    name.className = 'name';
    name.textContent = shortLabel(item);
    name.title = '';
    const tag = document.createElement('span');
    tag.className = 'tag';
    tag.textContent = [
      item.ext,
      item.size > 0 ? '~' + formatBytes(item.size) + ' (page hint)' : '',
      item.manifest ? 'stream manifest' : ''
    ].filter(Boolean).join(' \u00b7 ');
    row.appendChild(box);
    row.appendChild(cat);
    row.appendChild(name);
    row.appendChild(tag);
    fragment.appendChild(row);
  });
  list.appendChild(fragment);
}

function classifierConfig() {
  try {
    if (typeof MyDMClassify !== 'undefined' && MyDMClassify) return MyDMClassify.currentConfig();
  } catch (e) { /* fall back to the collector defaults */ }
  return null;
}

async function collect() {
  if (tabId < 0) { showError('No active web tab to scan.'); return; }
  $('refresh').disabled = true;
  $('download').disabled = true;
  showError('');
  try {
    const injected = await chrome.scripting.executeScript({
      target: { tabId },
      func: collectLinks,
      args: [classifierConfig()]
    });
    const result = injected && injected[0] && injected[0].result;
    if (!Array.isArray(result)) throw new Error('Collector returned no data');
    items = result.slice(0, 10000);
    selected = new Set();
    pruneSelection();
    renderList();
    $('results').textContent = '';
    if (!items.length) showError('No downloadable links found on this page.');
  } catch (e) {
    showError('Could not scan this tab. Browser-internal pages and some frames are not accessible.');
    items = [];
    renderList();
  } finally {
    $('refresh').disabled = false;
    $('download').disabled = false;
  }
}

async function downloadSelected() {
  const chosen = filtered().filter((i) => selected.has(i.url)).slice(0, BATCH_CAP);
  if (!chosen.length) { showError('Select at least one item first.'); return; }
  $('download').disabled = true;
  const resultsEl = $('results');
  resultsEl.textContent = 'Sending…';
  try {
    const response = await chrome.runtime.sendMessage({
      type: 'bulkDownload',
      // Page size hints are carried through with their kind preserved
      // (UNKNOWN for Resource Timing hints); they are never presented as a
      // verified complete size.
      items: chosen.map((i) => {
        const item = {
          url: i.url,
          title: shortLabel(i),
          filename: shortLabel(i),
          mimeType: ''
        };
        if (i.size > 0) {
          item.size = i.size;
          item.fileSize = i.size;
          item.sizeKind = 'UNKNOWN';
        }
        return item;
      }),
      tabUrl,
      tabTitle
    });
    resultsEl.textContent = '';
    if (!response || (!response.ok && !Array.isArray(response.results))) {
      const line = document.createElement('div');
      line.className = 'bad';
      line.textContent = 'Nothing was added: the MyDM native messaging host did not accept the batch (it may not be connected).';
      resultsEl.appendChild(line);
      return;
    }
    const results = Array.isArray(response.results) ? response.results : [];
    const okCount = results.filter((r) => r && r.ok).length;
    const badCount = results.length - okCount;
    const unconfirmed = Math.max(0, chosen.length - results.length);
    const summary = document.createElement('div');
    summary.textContent = `MyDM host accepted ${okCount} of ${chosen.length} file(s)` +
      (badCount ? `, ${badCount} failed` : '') +
      (unconfirmed ? `, ${unconfirmed} without a per-item result` : '') + '.';
    resultsEl.appendChild(summary);
    if (chosen.some((i) => i.manifest)) {
      const note = document.createElement('div');
      note.className = 'bad';
      note.textContent = 'Streaming playlists (M3U8/MPD) are sent as links only; MyDM does not download them as complete streams from this picker.';
      resultsEl.appendChild(note);
    }
    results.slice(0, 30).forEach((r, index) => {
      const line = document.createElement('div');
      line.className = r && r.ok ? 'ok' : 'bad';
      const label = chosen[index] ? shortLabel(chosen[index]) : 'item ' + (index + 1);
      let reason = '';
      if (r && !r.ok && r.error) {
        reason = ' \u2014 ' + String(r.error)
          .replace(/https?:\/\/\S+/gi, '[link]')
          .replace(/[\x00-\x1f\x7f]/g, ' ')
          .replace(/\s+/g, ' ')
          .trim()
          .slice(0, 80);
      }
      line.textContent = (r && r.ok ? '\u2713 ' : '\u2717 ') + label + reason;
      resultsEl.appendChild(line);
    });
    if (results.length > 30) {
      const more = document.createElement('div');
      more.textContent = '\u2026and ' + (results.length - 30) + ' more';
      resultsEl.appendChild(more);
    }
  } catch (e) {
    resultsEl.textContent = '';
    const line = document.createElement('div');
    line.className = 'bad';
    line.textContent = 'Could not send the batch: the MyDM native messaging host did not answer.';
    resultsEl.appendChild(line);
  } finally {
    $('download').disabled = false;
  }
}

function scheduleCollectAfterReload() {
  if (reloadPending) return;
  reloadPending = true;
  const timer = setTimeout(() => { reloadPending = false; collect(); }, 8000);
  const listener = (tabIdUpdated, changeInfo) => {
    if (tabIdUpdated !== tabId || changeInfo.status !== 'complete') return;
    chrome.tabs.onUpdated.removeListener(listener);
    clearTimeout(timer);
    setTimeout(() => { reloadPending = false; collect(); }, 1200);
  };
  chrome.tabs.onUpdated.addListener(listener);
}

document.addEventListener('DOMContentLoaded', async () => {
  renderCategories();
  try {
    const stored = await chrome.storage.local.get({ classifyConfig: null });
    if (stored && stored.classifyConfig && typeof MyDMClassify !== 'undefined' && MyDMClassify) {
      MyDMClassify.configure(stored.classifyConfig);
    }
  } catch (e) { /* defaults */ }
  await resolveTab();
  await collect();

  $('refresh').addEventListener('click', collect);
  $('download').addEventListener('click', downloadSelected);
  $('selectAll').addEventListener('change', (event) => {
    const visible = filtered();
    selected = event.target.checked ? new Set(visible.map((i) => i.url)) : new Set();
    renderList();
  });

  $('reload').addEventListener('click', () => { $('reloadModal').hidden = false; });
  $('reloadCancel').addEventListener('click', () => { $('reloadModal').hidden = true; });
  $('reloadConfirm').addEventListener('click', async () => {
    $('reloadModal').hidden = true;
    if (tabId < 0) return;
    scheduleCollectAfterReload();
    try { await chrome.tabs.reload(tabId); } catch (e) { reloadPending = false; }
  });
});
