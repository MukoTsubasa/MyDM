/* MyDM shared media classifier.
 *
 * One source of truth for "is this URL media / a manifest / a segment?" used
 * by the content script, the background worker and the bulk picker.  The
 * desktop app can override the lists through the /sync policy snapshot
 * (media_exts, media_types, manifest_exts, manifest_types, segment_exts,
 * url_patterns, noise_paths); any value that is absent or empty keeps the
 * built-in default below, so an older desktop app changes nothing.
 *
 * Pure data + helpers: no DOM, no chrome.* APIs.  Loaded with importScripts
 * in the MV3 worker, listed before content.js in the manifest, included by
 * bulk.html and read by the Node VM tests.
 */
(function (root) {
  'use strict';

  const DEFAULT_CONFIG = Object.freeze({
    // Direct media file extensions (lowercase, no leading dot).
    media_exts: ['mp4', 'webm', 'mkv', 'mov', 'avi', 'flv', 'm4v',
                 'mp3', 'm4a', 'aac', 'wav', 'ogg', 'opus', 'm3u8', 'mpd'],
    // Stream fragments: never offered or probed as complete files.
    segment_exts: ['ts', 'm4s', 'seg', 'ismt', 'cmfv', 'cmfa', 'cmft', 'vtt'],
    // Playlist URL suffixes and Content-Type substrings.
    manifest_exts: ['m3u8', 'mpd'],
    manifest_types: ['mpegurl', 'dash+xml'],
    // Content-Type prefixes treated as media.
    media_types: ['video/', 'audio/'],
    // Regular expressions matched against the full URL: extensionless
    // playlists and player endpoints (".../playlist/123").
    url_patterns: ['(?:m3u8|mpd|manifest|playlist|master\\.)(?:/|$|[?#])'],
    // Path segments that are API/analytics noise, never standalone media.
    noise_paths: ['api', 'ajax', 'rest', 'graphql', 'xhr', 'telemetry',
                  'analytics', 'beacon', 'pixel']
  });

  function cleanList(value, fallback, lower) {
    if (!Array.isArray(value)) return fallback.slice();
    const out = [];
    for (const item of value) {
      let text = String(item == null ? '' : item).trim();
      if (!text) continue;
      if (lower) {
        text = text.toLowerCase().replace(/^\.+/, '');
        if (!text) continue;
      }
      if (out.indexOf(text) < 0) out.push(text);
    }
    return out.length ? out : fallback.slice();
  }

  function cleanPatterns(value, fallback) {
    if (!Array.isArray(value)) return fallback.slice();
    const out = [];
    for (const item of value) {
      const text = String(item == null ? '' : item).trim();
      if (text) out.push(text);
    }
    return out.length ? out : fallback.slice();
  }

  function escapeRegExp(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function compilePatterns(list) {
    const out = [];
    for (const pattern of list) {
      try { out.push(new RegExp(pattern, 'i')); } catch (e) { /* ignore bad pattern */ }
    }
    return out;
  }

  let current = null;      // normalized config
  let compiled = null;     // derived regular expressions

  function build(config) {
    const source = config && typeof config === 'object' ? config : {};
    const normalized = {
      media_exts: cleanList(source.media_exts, DEFAULT_CONFIG.media_exts, true),
      segment_exts: cleanList(source.segment_exts, DEFAULT_CONFIG.segment_exts, true),
      manifest_exts: cleanList(source.manifest_exts, DEFAULT_CONFIG.manifest_exts, true),
      manifest_types: cleanList(source.manifest_types, DEFAULT_CONFIG.manifest_types, true),
      media_types: cleanList(source.media_types, DEFAULT_CONFIG.media_types, true),
      url_patterns: cleanPatterns(source.url_patterns, DEFAULT_CONFIG.url_patterns),
      noise_paths: cleanList(source.noise_paths, DEFAULT_CONFIG.noise_paths, true)
    };
    const alt = (list) => list.map(escapeRegExp).join('|');
    return {
      config: normalized,
      regex: {
        // A trailing slash before the query is common on signed links.
        media: new RegExp('\\.(?:' + alt(normalized.media_exts) + ')\\/?(?:[?#&]|$)', 'i'),
        segment: new RegExp('\\.(?:' + alt(normalized.segment_exts) + ')(?:[?#&]|$)', 'i'),
        manifest: new RegExp('\\.(?:' + alt(normalized.manifest_exts) + ')\\/?(?:[?#&]|$)', 'i'),
        noise: new RegExp('(?:^|\\/)(?:' + alt(normalized.noise_paths) + ')(?:\\/|$)', 'i'),
        url_patterns: compilePatterns(normalized.url_patterns)
      }
    };
  }

  function ensure() {
    if (!compiled) {
      const built = build(null);
      current = built.config;
      compiled = built.regex;
    }
    return compiled;
  }

  function configure(config) {
    const built = build(config);
    current = built.config;
    compiled = built.regex;
    return current;
  }

  function reset() {
    compiled = null;
    return configure(null);
  }

  function currentConfig() {
    ensure();
    return {
      media_exts: current.media_exts.slice(),
      segment_exts: current.segment_exts.slice(),
      manifest_exts: current.manifest_exts.slice(),
      manifest_types: current.manifest_types.slice(),
      media_types: current.media_types.slice(),
      url_patterns: current.url_patterns.slice(),
      noise_paths: current.noise_paths.slice()
    };
  }

  function httpUrl(raw, base) {
    try {
      const u = base ? new URL(String(raw), base) : new URL(String(raw));
      if (u.protocol === 'http:' || u.protocol === 'https:') return u;
    } catch (e) { /* invalid */ }
    return null;
  }

  // The pathname plus query (no scheme/host/fragment): extension checks look
  // here so signed links like "remote_control.php?file=4687.mp4&token=" work.
  function pathAndQuery(u) {
    return (u.pathname || '') + (u.search || '');
  }

  function isSegment(url, base) {
    const re = ensure().segment;
    const u = httpUrl(url, base);
    if (u) return re.test(pathAndQuery(u));
    return re.test(String(url == null ? '' : url));
  }

  function isManifestUrl(url, base) {
    const re = ensure().manifest;
    const u = httpUrl(url, base);
    if (u) return re.test(pathAndQuery(u));
    return re.test(String(url == null ? '' : url));
  }

  function isManifestMime(mime) {
    ensure();
    const text = String(mime == null ? '' : mime).toLowerCase();
    if (!text) return false;
    for (const t of current.manifest_types) if (text.indexOf(t) >= 0) return true;
    return false;
  }

  function isMediaMime(mime) {
    ensure();
    const text = String(mime == null ? '' : mime).toLowerCase().trim();
    if (!text) return false;
    if (isManifestMime(text)) return true;
    for (const t of current.media_types) if (text.indexOf(t) === 0) return true;
    return false;
  }

  // Document/error-response MIME types: a media-looking URL answered with
  // one of these is a soft error page (or login/JSON stub), never the media
  // itself, and its tiny Content-Length must not be shown as a file size.
  function isDocumentMime(mime) {
    const text = String(mime == null ? '' : mime).toLowerCase().trim();
    return /^(?:text\/html|application\/xhtml|application\/json|text\/plain|application\/xml)/.test(text);
  }

  function hasMediaExt(url, base) {
    const re = ensure().media;
    const u = httpUrl(url, base);
    if (u) return re.test(pathAndQuery(u));
    return re.test(String(url == null ? '' : url));
  }

  function matchesUrlPattern(url) {
    const text = String(url == null ? '' : url);
    for (const re of ensure().url_patterns) if (re.test(text)) return true;
    return false;
  }

  // Content-script admission test: media suffix, a configured stream-hint
  // pattern, or (when given) a media Content-Type.
  function looksLikeMedia(url, mime, base) {
    if (hasMediaExt(url, base)) return true;
    if (matchesUrlPattern(url)) return true;
    return !!(mime && isMediaMime(mime));
  }

  function isNoisePath(url, base) {
    const u = httpUrl(url, base);
    if (!u) return false;
    return ensure().noise.test(u.pathname || '');
  }

  // Background passive-detection admission test (replaces the old
  // viableMedia): rejects fragments and API noise, accepts media/playlist
  // MIME, media suffixes, playlist suffixes and configured URL patterns.
  function isViableMedia(url, contentType, base) {
    const u = httpUrl(url, base);
    if (!u) return false;
    if (isSegment(u.href)) return false;
    if (isNoisePath(u.href)) return false;
    const ct = String(contentType == null ? '' : contentType).toLowerCase().trim();
    if (ct && isMediaMime(ct)) return true;
    if (ct && isDocumentMime(ct)) return false;
    if (isManifestUrl(u.href)) return true;
    if (hasMediaExt(u.href)) return true;
    return matchesUrlPattern(u.href);
  }

  function extensionOf(url, base) {
    const u = httpUrl(url, base);
    const path = u ? u.pathname : String(url == null ? '' : url).split(/[?#]/)[0];
    const m = /\.([a-z0-9]{1,10})$/i.exec(String(path).replace(/\/+$/, ''));
    return m ? m[1].toLowerCase() : '';
  }

  const api = {
    DEFAULT_CONFIG,
    configure,
    reset,
    currentConfig,
    isSegment,
    isManifestUrl,
    isManifestMime,
    isMediaMime,
    isDocumentMime,
    hasMediaExt,
    looksLikeMedia,
    isNoisePath,
    isViableMedia,
    matchesUrlPattern,
    extensionOf,
    httpUrl
  };

  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.MyDMClassify = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
