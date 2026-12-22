/* Shared classifier (extension/classify.js): default verdicts, desktop
 * config overrides, and drift checks against the few remaining local copies
 * (MAIN-world HLS hook, serialized bulk collector fallback). */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const EXT = path.join(__dirname, '..', 'extension');
const Classify = require(path.join(EXT, 'classify.js'));

test('default classifier verdicts cover media, manifests, segments and noise', () => {
  Classify.reset();
  // Media extensions, including a signed link whose extension is followed by &token.
  assert.equal(Classify.looksLikeMedia('https://x.test/a.mp4'), true);
  assert.equal(Classify.looksLikeMedia('https://cdn.test/remote_control.php?file=4687.mp4&acctoken=abc'), true);
  assert.equal(Classify.looksLikeMedia('https://x.test/video.m3u8/?token=1'), true);
  // Stream-hint URL pattern for extensionless player endpoints.
  assert.equal(Classify.looksLikeMedia('https://x.test/playlist/123'), true);
  assert.equal(Classify.looksLikeMedia('https://x.test/watch.php?id=1'), false);
  assert.equal(Classify.looksLikeMedia('https://x.test/a.pdf'), false);
  // MIME tests (case-insensitive).
  assert.equal(Classify.isMediaMime('Video/MP4'), true);
  assert.equal(Classify.isMediaMime('audio/mpeg'), true);
  assert.equal(Classify.isMediaMime('application/vnd.apple.mpegurl'), true);
  assert.equal(Classify.isMediaMime('text/html'), false);
  assert.equal(Classify.isManifestMime('application/dash+xml'), true);
  assert.equal(Classify.isManifestMime('application/x-mpegURL'), true);
  // Manifest URL suffix / segment / noise.
  assert.equal(Classify.isManifestUrl('https://x.test/master.m3u8?t=1'), true);
  assert.equal(Classify.isManifestUrl('https://x.test/manifest.mpd'), true);
  assert.equal(Classify.isManifestUrl('https://x.test/master.m3u8/'), true);
  assert.equal(Classify.isManifestUrl('https://x.test/watch.php'), false);
  assert.equal(Classify.isSegment('https://x.test/seg-1.ts?token=1'), true);
  assert.equal(Classify.isSegment('https://x.test/photo.jpeg'), false, '.jpeg is not .seg/.ts');
  assert.equal(Classify.isSegment('https://x.test/seg/video.mp4'), false);
  assert.equal(Classify.isNoisePath('https://x.test/api/video.mp4'), true);
  assert.equal(Classify.isNoisePath('https://x.test/pixel/p.gif'), true);
  // Passive worker admission: suffix alone never overrides a non-media MIME.
  assert.equal(Classify.isViableMedia('https://cdn.test/remote_control.php?file=4687.mp4&acctoken=abc', ''), true);
  assert.equal(Classify.isViableMedia('https://x.test/a.php', 'text/html'), false);
  assert.equal(Classify.isViableMedia('https://x.test/a.ts', 'video/mp2t'), false);
  assert.equal(Classify.isViableMedia('https://x.test/playlist/123', 'application/vnd.apple.mpegurl'), true);
  assert.equal(Classify.isViableMedia('https://x.test/playlist/123', ''), true);
  assert.equal(Classify.isViableMedia('https://x.test/playlist/123', 'text/html'), false,
    'a hint-only URL never turns an HTML document response into media');
  assert.equal(Classify.isViableMedia('https://x.test/video.mp4', 'text/html'), false,
    'a media suffix cannot override an explicit HTML/JSON document type');
  assert.equal(Classify.isViableMedia('https://x.test/video.mp4', 'application/octet-stream'), true,
    'a generic binary type is still accepted by suffix');
  assert.equal(Classify.isDocumentMime('Text/HTML; charset=utf-8'), true);
  assert.equal(Classify.isDocumentMime('application/json'), true);
  assert.equal(Classify.isDocumentMime('video/mp4'), false);
  assert.equal(Classify.isViableMedia('not a url', 'video/mp4'), false);
  assert.equal(Classify.extensionOf('https://x.test/a/b.MP4?x=1'), 'mp4');
});

test('desktop config overrides extension/type/pattern lists; empty keeps defaults', () => {
  // media_exts: add ts as a direct media extension (segment list narrowed so
  // it is no longer treated as a fragment) and drop m3u8 from media exts.
  Classify.configure({ media_exts: ['.MP4', 'TS'], segment_exts: ['m4s'] });
  assert.equal(Classify.looksLikeMedia('https://x.test/a.ts'), true);
  assert.equal(Classify.hasMediaExt('https://x.test/a.mp4'), true);
  assert.equal(Classify.isSegment('https://x.test/a.ts'), false);
  assert.equal(Classify.isSegment('https://x.test/a.m4s'), true);
  assert.equal(Classify.hasMediaExt('https://x.test/a.m3u8'), false, 'removed from media_exts');
  assert.equal(Classify.isManifestUrl('https://x.test/a.m3u8'), true, 'still a manifest');

  // manifest_types override: dash+xml replaced by a custom substring.
  Classify.configure({ manifest_types: ['vnd.apple'] });
  assert.equal(Classify.isManifestMime('application/vnd.apple.mpegurl'), true);
  assert.equal(Classify.isManifestMime('application/dash+xml'), false);

  // media_types override.
  Classify.configure({ media_types: ['application/octet-stream'] });
  assert.equal(Classify.isMediaMime('application/octet-stream'), true);
  assert.equal(Classify.isMediaMime('video/mp4'), false);

  // url_patterns override + invalid pattern ignored.
  Classify.configure({ url_patterns: ['(?:watch|stream)/\\d+', '[unclosed'] });
  assert.equal(Classify.looksLikeMedia('https://x.test/stream/42'), true);
  assert.equal(Classify.looksLikeMedia('https://x.test/playlist/123'), false, 'default hint replaced');

  // noise_paths override.
  Classify.configure({ noise_paths: ['private'] });
  assert.equal(Classify.isNoisePath('https://x.test/private/a.mp4'), true);
  assert.equal(Classify.isNoisePath('https://x.test/api/a.mp4'), false);

  // Absent or empty values keep the built-in defaults.
  Classify.configure({ media_exts: [], manifest_types: [], url_patterns: [] });
  const cfg = Classify.currentConfig();
  assert.ok(cfg.media_exts.includes('mp4'));
  assert.ok(cfg.manifest_types.includes('dash+xml'));
  assert.ok(cfg.url_patterns.length >= 1);
  Classify.reset();
  assert.equal(Classify.looksLikeMedia('https://x.test/a.m3u8'), true);
  assert.equal(Classify.isSegment('https://x.test/a.ts'), true);
});

test('the MAIN-world HLS hook keeps the classifier manifest defaults in sync', () => {
  Classify.reset();
  const defaults = Classify.DEFAULT_CONFIG;
  const hook = fs.readFileSync(path.join(EXT, 'hls-hook.js'), 'utf8');
  const typeMatch = /const isManifestType = \(ct\) => \/([^/]+)\/i\.test/.exec(hook);
  assert.ok(typeMatch, 'hls-hook manifest type regex must be locatable');
  assert.deepEqual(typeMatch[1].split('|').map((s) => s.replace(/\\/g, '')),
    defaults.manifest_types,
    'hls-hook manifest_types drifted from classify.js defaults');
  const pathMatch = /return \/\\\.\(\?:([^)]+)\)/.exec(hook);
  assert.ok(pathMatch, 'hls-hook manifest suffix regex must be locatable');
  assert.deepEqual(pathMatch[1].split('|').map((s) => s.replace(/\\/g, '')),
    defaults.manifest_exts,
    'hls-hook manifest_exts drifted from classify.js defaults');
});

test('the bulk collector receives the classification snapshot and keeps fallback lists in sync', () => {
  Classify.reset();
  const bulk = fs.readFileSync(path.join(EXT, 'bulk.js'), 'utf8');
  assert.match(bulk, /args: \[classifierConfig\(\)\]/, 'executeScript passes the classify snapshot');
  assert.match(bulk, /alt\(cfg\.media_exts, FALLBACK\.media\)/);
  assert.match(bulk, /alt\(cfg\.segment_exts, FALLBACK\.segment\)/);
  assert.match(bulk, /alt\(cfg\.manifest_exts, FALLBACK\.manifest\)/);
  assert.match(bulk, /alt\(cfg\.noise_paths, FALLBACK\.noise\)/);
  const defaults = Classify.DEFAULT_CONFIG;
  const listOf = (key) => {
    const block = new RegExp(key + ':\\s*\\[([^\\]]+)\\]').exec(bulk);
    assert.ok(block, 'bulk FALLBACK.' + key + ' must be locatable');
    return block[1].split(',').map((s) => s.trim().replace(/^'|'$/g, '')).filter(Boolean);
  };
  assert.deepEqual(listOf('media'), defaults.media_exts, 'FALLBACK.media drifted');
  assert.deepEqual(listOf('segment'), defaults.segment_exts, 'FALLBACK.segment drifted');
  assert.deepEqual(listOf('manifest'), defaults.manifest_exts, 'FALLBACK.manifest drifted');
  assert.deepEqual(listOf('noise'), defaults.noise_paths, 'FALLBACK.noise drifted');
});

test('content and worker no longer carry private media/segment regex copies', () => {
  const content = fs.readFileSync(path.join(EXT, 'content.js'), 'utf8');
  const bg = fs.readFileSync(path.join(EXT, 'background.js'), 'utf8');
  assert.ok(!/const MEDIA_EXT\s*=/.test(content), 'content MEDIA_EXT duplicate removed');
  assert.ok(!/const SEGMENT_EXT\s*=/.test(content), 'content SEGMENT_EXT duplicate removed');
  assert.ok(!/const MANIFEST_EXT\s*=/.test(content), 'content MANIFEST_EXT duplicate removed');
  assert.ok(!/const STREAM_HINT\s*=/.test(content), 'content STREAM_HINT duplicate removed');
  assert.ok(!/const MEDIA_EXT\s*=/.test(bg), 'worker MEDIA_EXT duplicate removed');
  assert.ok(!/const SEGMENT_EXT\s*=/.test(bg), 'worker SEGMENT_EXT duplicate removed');
  assert.ok(!/const NOISE_PATH\s*=/.test(bg), 'worker NOISE_PATH duplicate removed');
  assert.match(bg, /importScripts\('classify\.js'\)/);
  assert.match(content, /Classify\.looksLikeMedia\(url, '', location\.href\)/);
  assert.match(content, /Classify\.isSegment\(u\.href\)/);
  assert.match(content, /Classify\.isManifestMime\(mime\)/);
  const manifest = JSON.parse(fs.readFileSync(path.join(EXT, 'manifest.json'), 'utf8'));
  const scripts = manifest.content_scripts && manifest.content_scripts[0] && manifest.content_scripts[0].js;
  assert.deepEqual(scripts, ['classify.js', 'content.js'], 'classify.js loads before content.js');
});
