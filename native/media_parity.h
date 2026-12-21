#pragma once

// Standalone manifest planner for native/main.cpp. This header does not fetch
// bytes, decrypt, concatenate, or invoke ffmpeg. All URLs are UTF-8 HTTP(S).
// A live HLS playlist is a snapshot: the caller must reload it to record live.
//
// Integration (preferred): call build_assembly_plan(initial_body,
// final_redirect_url, fetch) with a bounded WinHTTP fetch callback preserving
// the job's headers. The returned AssemblyPlan is executable IN ORDER:
//   fetches[0..] each carry their OWN resource (URL + already-resolved byte
//   range, implicit offsets folded in), their OWN key (URI + explicit IV
//   flag) and a resolved 16-byte `iv` (explicit IV, or media-sequence-derived
//   for encrypted HLS media; zero for clear items). Init/map items appear
//   exactly where the playlist/manifest changes them, before the first media
//   segment that needs them; media items follow in playlist/timeline order.
// For each fetch: request resource.url with range_header(resource), verify
// valid_range_response(resource, status, content_range, body_size) BEFORE
// decrypt/write, fetch key.uri (exactly 16 bytes) if key.uri is non-empty,
// decrypt with item.iv, then append the plaintext to the output in order.
// If plan.live.live_snapshot is true the plan is NOT complete (plan.complete
// is false): loop { fetch plan.live.reload_url; feed the fresh plan to a
// media_parity::LiveSession (ingest()); execute only the returned fetches
// in order, sleeping session.next_poll_delay_seconds() between polls }
// until an ingest reports end_list/complete. LiveSession suppresses
// unchanged inits across reloads, rejects sliding-window gaps/regressions
// and inconsistent overlaps fail-closed, and preserves per-item keys/IVs
// (key rotation + sequence-derived IVs) across the reload boundary.
// new_live_segments() remains as the lower-level dedupe primitive.
// Static DASH SegmentBase is planned by parse_dash()/
// parse_dash_live()/build_assembly_plan() like SegmentList/SegmentTemplate:
// the selected Representation's SegmentBase (inherited Representation >
// AdaptationSet > Period > MPD, deepest scope wins per field, mirroring
// SegmentTemplate) must carry an indexRange (on SegmentBase or its
// Initialization) and a SegmentTimeline whose S @d values are byte lengths
// (this planner's established contract: @d is a byte length here, NOT the
// spec's timeline duration; an explicit S @range/@mediaRange, when present,
// must additionally match @d). No sidx Segment Index box is fetched or
// parsed: without a timeline the index alone cannot prove media offsets
// here, so a timeline (and indexRange) remain required in both forms.
//
// Single-file form (unchanged): Initialization @range present. Media and
// init live in the resource named by Initialization @sourceURL (or the
// BaseURL chain when @sourceURL is absent); media ranges are cumulative
// from the end of the init range, skipping an indexRange that immediately
// follows it; explicit ranges must match that contiguous cursor.
//
// Separate-file form: Initialization @range absent and @sourceURL present.
// Per ISO/IEC 23009-1 SegmentBase/Initialization semantics, @sourceURL
// names the initialization-segment resource only; when @range is absent
// the initialization segment is that whole resource. Media segments are
// byte ranges of the (distinct) resource named by the Representation
// BaseURL chain -- the same defaulting rule by which SegmentList media
// URLs and SegmentTemplate media are resolved against BaseURL, with
// @sourceURL overriding it for the init segment alone (the single-file
// form above is the degenerate case in which that override happens to
// name the media file, which is exactly why @range is present there).
// Hence this form is accepted only when a BaseURL-chain element identifies
// a non-directory media resource distinct from the resolved @sourceURL;
// a whole-file init on the media resource itself (absent @sourceURL, or
// @sourceURL resolving to the media BaseURL), a missing/directory media
// BaseURL, or a directory @sourceURL is ambiguous -- the init would
// overlap every media range and a concatenated init+media assembly would
// duplicate bytes -- and is rejected fail-closed. The init fetch is the
// whole @sourceURL resource with NO Range header (range.present=false;
// the executor's valid_range_response then expects a plain 200), emitted
// first via the existing Segment.init slot (clear key: DASH
// encryption/DRM is rejected before scheme handling); no executor change
// is needed because SegmentList/SegmentTemplate inits already use the
// same whole-resource shape. Proven media-start anchors for this form,
// on the media file: (a) indexRange at offset 0 -- media follows it
// contiguously, mirroring the single-file adjacency skip; (b) an explicit
// first S @range/@mediaRange anchored at offset 0 or exactly at the end
// of indexRange (e.g. a file starting [styp][sidx][moof...]); every later
// segment must then be contiguous with the cursor. An implicit (bare @d)
// first segment with indexRange not at offset 0 is unprovable -- bytes
// before the index may be media, a header box, or padding -- so it is
// rejected and explicit ranges are required. indexRange/media overlap on
// the media file is rejected in all cases; init/media overlap cannot
// arise across distinct resources. Dynamic SegmentBase MPDs (both forms)
// are rejected fail-closed even via build_dash_live_plan(): a sliding
// timeline window cannot prove byte offsets across snapshots, so no live
// descriptor is produced for them (documented gap, see parse_dash_impl).
// Dynamic DASH is planned ONLY through the separate build_dash_live_plan()
// entry (build_assembly_plan()/parse_dash()/plan_manifest() still reject
// type="dynamic" fail-closed, unchanged): a DashLiveSession ingests
// successive AssemblyPlans from reloaded MPD snapshots and emits only new
// segment fetches, mirroring the HLS LiveSession loop above. DRM
// (ContentProtection / SAMPLE-AES / skd / PlayReady / FairPlay markers),
// A/V-mux requirements and unsupported segment schemes still fail closed
// with media_parity::Error at plan time -- never mid-download.
// plan_manifest()/assembly_order() remain for backward compatibility.
// The caller remains responsible for cancellation, retries, key caching,
// disk writes, authenticated requests, and any separately reviewed remux
// subprocess (ffmpeg remux is a post-assembly boundary: only after the
// ordered plaintext file is fully written and closed).
#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <limits>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace media_parity {

inline constexpr size_t max_manifest_bytes = 2 * 1024 * 1024;
inline constexpr size_t max_segments = 10000;
inline constexpr size_t max_nodes = 40000;

struct Error : std::runtime_error { using std::runtime_error::runtime_error; };
struct ByteRange {
    uint64_t offset = 0, length = 0;
    bool present = false;
};
struct Resource {
    std::string url;
    ByteRange range;
};
struct Key {
    std::string uri; // empty means METHOD=NONE
    std::array<uint8_t, 16> iv{};
    bool explicit_iv = false;
};
struct Segment {
    Resource media;
    std::optional<Resource> init;
    Key key;
    Key init_key; // capture the active key at EXT-X-MAP, not at media URI
    uint64_t sequence = 0;
};
struct Variant {
    std::string url;
    uint64_t bandwidth = 0;
    std::string resolution;
};
// Explicit descriptor for the live-reload loop. For a VOD/end-list or DASH
// plan live_snapshot=false and reload_url is empty (plan is complete). For
// an HLS playlist without #EXT-X-ENDLIST, playlist_url/reload_url is the
// final (post-redirect) media-playlist URL to poll again; first/last/next
// delimit the media-sequence window covered by this snapshot so the caller
// can dedupe reloads (see new_live_segments) and detect sliding-window gaps.
struct LiveReload {
    bool live_snapshot = false;
    bool end_list = false;
    std::string playlist_url; // initial (final-redirect) playlist URL
    std::string reload_url; // == playlist_url iff live_snapshot, else empty
    uint64_t media_sequence = 0; // #EXT-X-MEDIA-SEQUENCE of the snapshot
    uint64_t first_sequence = 0;
    uint64_t last_sequence = 0;
    uint64_t next_sequence = 0; // last_sequence + 1 (overflow-checked)
    uint64_t target_duration = 0; // #EXT-X-TARGETDURATION seconds, 0 if absent
    bool has_target_duration = false;
    bool has_segments = false;
};
struct HlsPlaylist {
    bool master = false;
    bool end_list = false; // false => only a live snapshot; reload, do not mark complete
    uint64_t media_sequence = 0;
    std::string source_url; // playlist URL this was parsed against
    uint64_t target_duration = 0;
    bool has_target_duration = false;
    std::vector<Variant> variants; // descending bandwidth, stable on ties
    std::vector<Segment> segments;
};
// Descriptor for one DASH MPD snapshot, populated by parse_dash_live() /
// build_dash_live_plan() (and, for static MPDs, parse_dash()). This is the
// explicit completion flag DashLiveSession keys on: complete is true iff
// the MPD type is NOT "dynamic" (type absent or "static"); a dynamic
// snapshot has live_snapshot=true, complete=false and reload_url set.
struct DashLiveDescriptor {
    bool live_snapshot = false; // type="dynamic" (live entry point only)
    bool complete = false; // type absent/static: no reload needed
    bool dynamic_mpd = false;
    std::string mpd_type; // raw type attr: "", "static" or "dynamic"
    std::string source_url; // final (post-redirect) MPD URL of this snapshot
    std::string reload_url; // == source_url iff live_snapshot, else empty
    double update_period_seconds = 0; // minimumUpdatePeriod; 0 if absent
    bool has_update_period = false;
    std::string availability_start_time; // raw attr, presence only (not parsed)
    bool has_availability_start_time = false;
    double period_start_seconds = 0; // Period@start where present (live entry)
    bool has_period_start = false;
    double period_duration_seconds = 0; // Period@duration where present (live entry)
    bool has_period_duration = false;
    std::string representation_id; // selected Representation (existing selection)
    uint64_t bandwidth = 0;
    bool has_segments = false;
    size_t segment_count = 0;
};
struct DashPlan {
    std::vector<Segment> segments; // one selected Representation, not A/V muxing
    std::string representation_id;
    uint64_t bandwidth = 0;
    std::string source_url;
    bool live_snapshot = false; // true only via parse_dash_live() dynamic MPDs
    DashLiveDescriptor dash_live{};
};
struct ManifestPlan {
    std::string kind; // "hls" or "dash"
    std::string source_url; // final URL of the selected media manifest
    bool live_snapshot = false;
    std::vector<Segment> segments;
    // Extended execution metadata (defaults keep 4-field aggregate use valid).
    bool end_list = false; // HLS #EXT-X-ENDLIST; true for static DASH
    bool complete = false; // !live_snapshot && end_list-or-static-dash
    LiveReload live{};
    DashLiveDescriptor dash_live{}; // DASH only: dynamic/static + update period
    std::string representation_id{}; // DASH only
    uint64_t bandwidth = 0; // DASH selected Representation bandwidth
};
struct FetchItem {
    Resource resource;
    Key key;
    uint64_t sequence = 0; // for AES-128 IV derivation on media segments
    bool initialization = false;
};
// One executable step: fetch resource (with its resolved range), decrypt
// with key/iv iff key.uri is non-empty, append plaintext in order. `iv` is
// fully resolved at plan time so the executor never re-derives it -- and
// never reuses one global key/IV across a key rotation.
struct AssemblyItem {
    Resource resource;
    Key key;
    std::array<uint8_t, 16> iv{};
    uint64_t sequence = 0;
    bool initialization = false;
    bool encrypted() const { return !key.uri.empty(); }
};
struct AssemblyPlan {
    std::string kind; // "hls" or "dash"
    std::string source_url;
    bool live_snapshot = false;
    bool end_list = false;
    bool complete = false; // false iff live_snapshot: caller must reload
    LiveReload live{};
    DashLiveDescriptor dash_live{}; // DASH only (empty for HLS/hand-built)
    std::vector<Segment> segments; // planned segments (per-segment keys)
    std::vector<AssemblyItem> fetches; // in exact fetch/decrypt/write order
    std::string representation_id; // DASH only
    uint64_t bandwidth = 0; // DASH only
};
using ExecutionPlan = AssemblyPlan;

inline std::string trim(std::string_view s) {
    size_t a = 0, b = s.size();
    while (a < b && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
    while (b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
    return std::string(s.substr(a, b - a));
}
inline bool starts(std::string_view s, std::string_view p) {
    return s.size() >= p.size() && s.substr(0, p.size()) == p;
}
inline uint64_t unsigned_number(std::string_view s, const char* what) {
    if (s.empty()) throw Error(std::string("missing ") + what);
    uint64_t value = 0;
    for (char c : s) {
        if (c < '0' || c > '9' ||
            value > (std::numeric_limits<uint64_t>::max() - uint64_t(c - '0')) / 10)
            throw Error(std::string("invalid or overflowing ") + what);
        value = value * 10 + uint64_t(c - '0');
    }
    return value;
}
inline uint64_t add(uint64_t a, uint64_t b) {
    if (a > std::numeric_limits<uint64_t>::max() - b)
        throw Error("segment offset/sequence overflow");
    return a + b;
}
inline void cap(std::string_view text) {
    if (text.size() > max_manifest_bytes) throw Error("manifest exceeds 2 MiB limit");
}
inline std::string lower(std::string value) {
    for (char& c : value) c = char(std::tolower(static_cast<unsigned char>(c)));
    return value;
}
inline void check_url_bytes(std::string_view url) {
    if (url.size() > 8192) throw Error("media URL exceeds limit");
    for (unsigned char c : url)
        if (c <= 0x20 || c == 0x7f || c == '\\')
            throw Error("invalid media URL control or whitespace");
}
inline int hex_digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}
inline std::string utf8_codepoint(uint32_t n) {
    if (!n || n > 0x10ffff || (n >= 0xd800 && n <= 0xdfff))
        throw Error("invalid XML character reference");
    if (n < 128) return std::string(1, char(n));
    if (n < 2048) return {char(0xc0 | (n >> 6)), char(0x80 | (n & 63))};
    if (n < 65536) return {char(0xe0 | (n >> 12)), char(0x80 | ((n >> 6) & 63)),
                           char(0x80 | (n & 63))};
    return {char(0xf0 | (n >> 18)), char(0x80 | ((n >> 12) & 63)),
            char(0x80 | ((n >> 6) & 63)), char(0x80 | (n & 63))};
}
inline std::string xml_unescape(std::string_view s) {
    std::string out;
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] != '&') { out += s[i]; continue; }
        size_t end = s.find(';', i + 1);
        if (end == s.npos || end - i > 12) throw Error("invalid XML entity");
        auto entity = s.substr(i + 1, end - i - 1);
        if (entity == "amp") out += '&';
        else if (entity == "quot") out += '"';
        else if (entity == "apos") out += '\'';
        else if (entity == "lt") out += '<';
        else if (entity == "gt") out += '>';
        else if (starts(entity, "#")) {
            bool hex = starts(entity, "#x") || starts(entity, "#X");
            auto digits = entity.substr(hex ? 2 : 1);
            if (digits.empty()) throw Error("invalid XML character reference");
            uint32_t n = 0;
            for (char c : digits) {
                int digit = hex ? hex_digit(c) : (c >= '0' && c <= '9' ? c - '0' : -1);
                int radix = hex ? 16 : 10;
                if (digit < 0 || n > (0x10ffffu - uint32_t(digit)) / uint32_t(radix))
                    throw Error("invalid XML character reference");
                n = n * uint32_t(radix) + uint32_t(digit);
            }
            out += utf8_codepoint(n);
        } else throw Error("unsupported XML entity");
        i = end;
    }
    return out;
}
inline std::string hls_uri(std::string value) {
    // Unlike XML, an HLS attribute may contain literal ampersands in a query.
    size_t pos = 0;
    while ((pos = value.find("&amp;", pos)) != value.npos) {
        value.replace(pos, 5, "&");
        ++pos;
    }
    return value;
}

// RFC 3986-style resolution of HTTP(S) URLs (no filesystem paths, fragments,
// credentials, or non-HTTP schemes). Refuse bad schemes instead of fetching them.
inline std::string resolve_url(const std::string& base, const std::string& reference) {
    check_url_bytes(base);
    auto parse = [](const std::string& input) {
        size_t scheme = input.find("://");
        if (scheme == std::string::npos) throw Error("HTTP(S) URL required");
        std::string kind = lower(input.substr(0, scheme));
        if (kind != "http" && kind != "https") throw Error("unsupported URL scheme");
        size_t authority_end = input.find_first_of("/?#", scheme + 3);
        std::string authority = input.substr(scheme + 3,
            authority_end == input.npos ? input.npos : authority_end - scheme - 3);
        if (authority.empty() || authority.find('@') != authority.npos ||
            authority.find_first_of(" \t\r\n\\") != authority.npos)
            throw Error("invalid URL authority");
        return std::pair<std::string, std::string>{
            kind + "://" + authority,
            authority_end == input.npos ? "/" : input.substr(authority_end)};
    };
    auto [origin, base_path] = parse(base);
    const std::string base_origin = origin;
    // The manifest query may carry a session token that child URLs need.
    std::string base_query;
    if (size_t q = base_path.find('?'); q != base_path.npos) {
        const size_t hash = base_path.find('#', q);
        base_query = base_path.substr(
            q, hash == base_path.npos ? base_path.npos : hash - q);
    }
    std::string rel = trim(reference);
    if (rel.empty()) return base;
    check_url_bytes(rel);
    size_t colon = rel.find(':');
    size_t slash = rel.find_first_of("/?#");
    if (colon != rel.npos && (slash == rel.npos || colon < slash)) {
        auto [other, path] = parse(rel);
        origin = std::move(other);
        rel = std::move(path);
    } else if (starts(rel, "//")) {
        auto [other, path] = parse(origin.substr(0, origin.find(':')) + ":" + rel);
        origin = std::move(other);
        rel = std::move(path);
    } else if (rel[0] == '#') {
        size_t hash = base_path.find('#');
        if (hash != base_path.npos) base_path.resize(hash);
        return origin + base_path + rel;
    } else if (rel[0] == '?') {
        return origin + base_path.substr(0, base_path.find_first_of("?#")) + rel;
    } else if (rel[0] != '/') {
        std::string path = base_path.substr(0, base_path.find_first_of("?#"));
        size_t last = path.rfind('/');
        rel = path.substr(0, last == path.npos ? 0 : last + 1) + rel;
    }
    size_t suffix = rel.find_first_of("?#");
    std::string path = rel.substr(0, suffix);
    std::string query = suffix == rel.npos ? "" : rel.substr(suffix);
    std::vector<std::string> components;
    bool trailing = !path.empty() && (path.back() == '/' ||
        (path.size() >= 2 && path.substr(path.size() - 2) == "/.") ||
        (path.size() >= 3 && path.substr(path.size() - 3) == "/.."));
    for (size_t i = 0; i < path.size();) {
        size_t j = path.find('/', i);
        if (j == path.npos) j = path.size();
        std::string part = path.substr(i, j - i);
        if (part == "..") { if (!components.empty()) components.pop_back(); }
        else if (!part.empty() && part != ".") components.push_back(part);
        i = j == path.size() ? j : j + 1;
    }
    std::string result = origin + "/";
    for (size_t i = 0; i < components.size(); ++i) {
        if (i) result += '/';
        result += components[i];
    }
    if (trailing && !components.empty()) result += '/';
    // D4: inherit the manifest query only for a same-origin child that has no
    // query of its own.
    if (query.empty() && !base_query.empty() &&
        lower(origin) == lower(base_origin))
        query = base_query;
    return result + query;
}

inline std::map<std::string, std::string> attributes(std::string_view raw) {
    std::map<std::string, std::string> out;
    for (size_t i = 0; i < raw.size();) {
        while (i < raw.size() && (raw[i] == ',' ||
               std::isspace(static_cast<unsigned char>(raw[i])))) ++i;
        if (i == raw.size()) break;
        size_t start = i;
        while (i < raw.size() && (std::isalnum(static_cast<unsigned char>(raw[i])) ||
                                  raw[i] == '-')) ++i;
        if (i == start || i == raw.size() || raw[i] != '=')
            throw Error("invalid HLS attribute list");
        std::string name(raw.substr(start, i++ - start));
        std::string value;
        if (i < raw.size() && raw[i] == '"') {
            size_t end = raw.find('"', ++i);
            if (end == raw.npos) throw Error("unterminated HLS attribute");
            value = std::string(raw.substr(i, end - i));
            i = end + 1;
        } else {
            size_t end = raw.find(',', i);
            value = trim(raw.substr(i, end == raw.npos ? raw.npos : end - i));
            i = end == raw.npos ? raw.size() : end;
        }
        if (i < raw.size() && raw[i] != ',') throw Error("invalid HLS attribute separator");
        out[name] = std::move(value);
    }
    return out;
}
inline std::string attr(const std::map<std::string, std::string>& a,
                        const std::string& name) {
    auto it = a.find(name);
    return it == a.end() ? "" : it->second;
}
inline std::array<uint8_t, 16> parse_iv(std::string_view raw) {
    if (starts(raw, "0x") || starts(raw, "0X")) raw.remove_prefix(2);
    if (raw.empty() || raw.size() > 32) throw Error("HLS AES IV must fit 128 bits");
    std::array<uint8_t, 16> result{};
    // HLS IV is a hexadecimal integer, left-padded to 16 bytes.
    size_t dest = 32 - raw.size();
    for (char c : raw) {
        int n = hex_digit(c);
        if (n < 0) throw Error("invalid HLS AES IV");
        if (dest % 2 == 0) result[dest / 2] = uint8_t(n << 4);
        else result[dest / 2] |= uint8_t(n);
        ++dest;
    }
    return result;
}
inline std::array<uint8_t, 16> iv_for(const Key& key, uint64_t sequence) {
    if (key.explicit_iv) return key.iv;
    std::array<uint8_t, 16> iv{};
    uint64_t n = sequence;
    for (int i = 15; i >= 8; --i) { iv[i] = uint8_t(n); n >>= 8; }
    return iv;
}
inline std::array<uint8_t, 16> iv_for(const Segment& segment) {
    return iv_for(segment.key, segment.sequence);
}
inline std::array<uint8_t, 16> iv_for(const FetchItem& item) {
    if (item.initialization && !item.key.uri.empty() && !item.key.explicit_iv)
        throw Error("encrypted HLS map requires an explicit IV");
    return iv_for(item.key, item.sequence);
}
inline ByteRange parse_hls_range(const std::string& value, uint64_t previous_end,
                                  bool can_implicit) {
    size_t at = value.find('@');
    uint64_t length = unsigned_number(value.substr(0, at), "HLS byte range length");
    if (!length) throw Error("zero-length HLS byte range");
    uint64_t offset = at == value.npos
        ? (can_implicit ? previous_end : throw Error("implicit HLS byte range has no predecessor"))
        : unsigned_number(value.substr(at + 1), "HLS byte range offset");
    add(offset, length);
    return {offset, length, true};
}
inline std::string range_header(const Resource& resource) {
    if (!resource.range.present) return "";
    return "bytes=" + std::to_string(resource.range.offset) + "-" +
           std::to_string(add(resource.range.offset, resource.range.length) - 1);
}
// D3: a resource requested from its start needs no Range header (some CDNs
// reject any Range on segments); a non-zero offset still does.
inline bool range_needed(const Resource& resource) {
    return resource.range.present && resource.range.offset != 0;
}
// Callers must reject status 200 or an absent/mismatched Content-Range for a
// range request; never concatenate an entire resource in place of a slice.
inline bool valid_range_response(const Resource& resource, int status,
                                 std::string_view content_range, uint64_t body_size) {
    if (!resource.range.present) return status == 200;
    if (status != 206 || body_size != resource.range.length ||
        !starts(content_range, "bytes ")) return false;
    content_range.remove_prefix(6);
    size_t dash = content_range.find('-'), slash = content_range.find('/');
    if (dash == content_range.npos || slash == content_range.npos || dash >= slash)
        return false;
    try {
        return unsigned_number(content_range.substr(0, dash), "Content-Range") ==
                   resource.range.offset &&
               unsigned_number(content_range.substr(dash + 1, slash - dash - 1),
                               "Content-Range") ==
                   add(resource.range.offset, resource.range.length) - 1 &&
               (content_range.substr(slash + 1) == "*" ||
                unsigned_number(content_range.substr(slash + 1), "Content-Range total") >=
                    add(resource.range.offset, resource.range.length));
    } catch (const Error&) { return false; }
}
inline bool drm_marker(std::string_view value) {
    std::string s = lower(std::string(value));
    return s.find("skd://") != s.npos ||
           s.find("com.apple.streamingkeydelivery") != s.npos ||
           s.find("com.microsoft.playready") != s.npos ||
           s.find("edef8ba9") != s.npos;
}

inline HlsPlaylist parse_hls(std::string_view text, const std::string& base) {
    cap(text);
    HlsPlaylist out;
    out.source_url = base;
    Key key, map_key;
    std::optional<Resource> init;
    std::optional<std::string> pending_range;
    std::optional<Variant> pending_variant;
    std::string last_range_url, last_map_url;
    uint64_t last_range_end = 0, last_map_end = 0;
    bool first = true;
    for (size_t pos = 0; pos < text.size();) {
        size_t end = text.find('\n', pos);
        if (end == text.npos) end = text.size();
        if (end - pos > 8192) throw Error("HLS line exceeds 8192 bytes");
        std::string line = trim(text.substr(pos, end - pos));
        pos = end == text.size() ? end : end + 1;
        if (line.empty()) continue;
        if (first) {
            first = false;
            if (starts(line, "\xef\xbb\xbf")) line.erase(0, 3);
            if (line != "#EXTM3U") throw Error("invalid HLS header");
            continue;
        }
        if (pending_variant && line[0] != '#') {
            pending_variant->url = resolve_url(base, line);
            out.variants.push_back(*pending_variant);
            pending_variant.reset();
            if (out.variants.size() > 1024) throw Error("too many HLS variants");
            continue;
        }
        if (starts(line, "#EXT-X-STREAM-INF:")) {
            if (pending_variant) throw Error("HLS variant has no URI");
            auto a = attributes(std::string_view(line).substr(18));
            if (!attr(a, "AUDIO").empty())
                throw Error("HLS alternate audio rendition requires A/V muxing");
            Variant v;
            std::string bw = attr(a, "BANDWIDTH");
            if (bw.empty() || bw == "0") bw = attr(a, "AVERAGE-BANDWIDTH");
            if (!bw.empty()) v.bandwidth = unsigned_number(bw, "HLS bandwidth");
            v.resolution = attr(a, "RESOLUTION");
            pending_variant = std::move(v);
        } else if (starts(line, "#EXT-X-MEDIA:")) {
            auto a = attributes(std::string_view(line).substr(13));
            if (attr(a, "TYPE") == "AUDIO")
                throw Error("HLS alternate audio rendition requires A/V muxing");
        } else if (starts(line, "#EXT-X-MEDIA-SEQUENCE:")) {
            if (!out.segments.empty()) throw Error("late HLS media sequence");
            out.media_sequence = unsigned_number(line.substr(22), "HLS media sequence");
        } else if (starts(line, "#EXT-X-TARGETDURATION:")) {
            if (!out.segments.empty()) throw Error("late HLS target duration");
            out.target_duration =
                unsigned_number(line.substr(22), "HLS target duration");
            out.has_target_duration = true;
        } else if (starts(line, "#EXT-X-KEY:")) {
            auto a = attributes(std::string_view(line).substr(11));
            std::string method = attr(a, "METHOD");
            if (method == "NONE") key = {};
            else if (method == "AES-128" && (attr(a, "KEYFORMAT").empty() ||
                                              attr(a, "KEYFORMAT") == "identity")) {
                if (attr(a, "URI").empty() || drm_marker(attr(a, "URI")))
                    throw Error("missing or DRM-protected HLS AES key URI");
                key = {};
                key.uri = resolve_url(base, hls_uri(attr(a, "URI")));
                if (!attr(a, "IV").empty()) {
                    key.iv = parse_iv(attr(a, "IV"));
                    key.explicit_iv = true;
                }
            } else throw Error("unsupported HLS encryption/DRM method or key format");
        } else if (starts(line, "#EXT-X-SESSION-KEY:") ||
                   starts(line, "#EXT-X-DRM:")) {
            throw Error("unsupported HLS session key/DRM");
        } else if (starts(line, "#EXT-X-MAP:")) {
            auto a = attributes(std::string_view(line).substr(11));
            std::string url = attr(a, "URI");
            if (url.empty()) throw Error("HLS map has no URI");
            Resource r;
            r.url = resolve_url(base, hls_uri(url));
            if (!attr(a, "BYTERANGE").empty())
                r.range = parse_hls_range(attr(a, "BYTERANGE"), last_map_end,
                                          r.url == last_map_url);
            last_map_url = r.range.present ? r.url : "";
            last_map_end = r.range.present ? add(r.range.offset, r.range.length) : 0;
            if (!key.uri.empty() && !key.explicit_iv)
                throw Error("encrypted HLS map requires an explicit IV");
            init = std::move(r);
            map_key = key;
        } else if (starts(line, "#EXT-X-BYTERANGE:")) {
            pending_range = line.substr(17);
        } else if (line == "#EXT-X-ENDLIST") {
            out.end_list = true;
        } else if (starts(line, "#EXT-X-PART:") || starts(line, "#EXT-X-PRELOAD-HINT:") ||
                   starts(line, "#EXT-X-SKIP:") || starts(line, "#EXT-X-I-FRAMES-ONLY") ||
                   starts(line, "#EXT-X-DISCONTINUITY") ||
                   starts(line, "#EXT-X-DEFINE:")) {
            throw Error("unsupported HLS partial/discontinuous/variable playlist");
        } else if (line[0] != '#') {
            if (line.find("{$") != line.npos) throw Error("unsupported HLS variable URI");
            Segment seg;
            seg.media.url = resolve_url(base, line);
            if (pending_range) {
                seg.media.range = parse_hls_range(*pending_range, last_range_end,
                                                   seg.media.url == last_range_url);
                pending_range.reset();
            }
            last_range_url = seg.media.range.present ? seg.media.url : "";
            last_range_end = seg.media.range.present
                ? add(seg.media.range.offset, seg.media.range.length) : 0;
            seg.sequence = add(out.media_sequence, out.segments.size());
            seg.key = key;
            seg.init = init;
            seg.init_key = map_key;
            out.segments.push_back(std::move(seg));
            if (out.segments.size() > max_segments) throw Error("too many HLS segments");
        }
    }
    if (first) throw Error("empty HLS playlist");
    if (pending_variant || pending_range) throw Error("incomplete HLS playlist");
    if (!out.variants.empty() && !out.segments.empty())
        throw Error("mixed HLS master/media playlist");
    out.master = !out.variants.empty();
    if (out.master) {
        std::stable_sort(out.variants.begin(), out.variants.end(),
                         [](const Variant& a, const Variant& b) {
                             return a.bandwidth > b.bandwidth;
                         });
    } else if (out.segments.empty()) throw Error("HLS playlist contains no media segments");
    return out;
}
// Height from a "WIDTHxHEIGHT" RESOLUTION label; 0 when absent/unparseable.
inline unsigned variant_height(const std::string& resolution) {
    size_t x = resolution.find_first_of("xX");
    if (x == std::string::npos || x + 1 >= resolution.size()) return 0;
    unsigned height = 0;
    for (size_t i = x + 1; i < resolution.size(); ++i) {
        if (!std::isdigit(static_cast<unsigned char>(resolution[i]))) break;
        height = height * 10 + unsigned(resolution[i] - '0');
    }
    return height;
}
// Variants are bandwidth-sorted. max_height == 0 keeps the old behaviour
// (highest bandwidth). With a cap, the highest-bandwidth variant at or below
// it wins; if the cap excludes everything, the lowest variant is used so a
// download still happens instead of failing.
inline const Variant& select_variant(const HlsPlaylist& playlist,
                                     unsigned max_height = 0) {
    if (!playlist.master || playlist.variants.empty()) throw Error("not an HLS master playlist");
    if (max_height == 0) return playlist.variants.front();
    for (const Variant& v : playlist.variants) {
        unsigned height = variant_height(v.resolution);
        if (height == 0 || height <= max_height) return v;
    }
    return playlist.variants.back();
}
// Build the reload descriptor for one media-playlist snapshot. `playlist_url`
// must be the final (post-redirect) URL the snapshot was fetched from.
inline LiveReload live_reload_descriptor(const HlsPlaylist& playlist,
                                         const std::string& playlist_url) {
    LiveReload live;
    live.end_list = playlist.end_list;
    live.live_snapshot = !playlist.end_list;
    live.playlist_url = playlist_url;
    live.reload_url = live.live_snapshot ? playlist_url : std::string();
    live.media_sequence = playlist.media_sequence;
    live.target_duration = playlist.target_duration;
    live.has_target_duration = playlist.has_target_duration;
    live.has_segments = !playlist.segments.empty();
    if (live.has_segments) {
        live.first_sequence = playlist.segments.front().sequence;
        live.last_sequence = playlist.segments.back().sequence;
        live.next_sequence = add(live.last_sequence, 1);
    } else {
        live.first_sequence = live.next_sequence = playlist.media_sequence;
        live.last_sequence = playlist.media_sequence;
    }
    return live;
}
inline std::vector<FetchItem> assembly_order(const std::vector<Segment>& segments) {
    std::vector<FetchItem> order;
    std::optional<Resource> previous_init;
    Key previous_key;
    for (const Segment& segment : segments) {
        if (segment.init &&
            (!previous_init || segment.init->url != previous_init->url ||
             segment.init->range.present != previous_init->range.present ||
             segment.init->range.offset != previous_init->range.offset ||
             segment.init->range.length != previous_init->range.length ||
             segment.init_key.uri != previous_key.uri ||
             segment.init_key.iv != previous_key.iv ||
             segment.init_key.explicit_iv != previous_key.explicit_iv)) {
            order.push_back({*segment.init, segment.init_key, segment.sequence, true});
        }
        previous_init = segment.init;
        previous_key = segment.init_key;
        order.push_back({segment.media, segment.key, segment.sequence, false});
    }
    return order;
}

namespace detail {
struct Node {
    std::string name, text;
    std::map<std::string, std::string> attrs;
    std::vector<size_t> children;
    size_t parent = 0;
};
inline std::string local(std::string_view name) {
    size_t i = name.find(':');
    return std::string(name.substr(i == name.npos ? 0 : i + 1));
}
inline bool name_char(char c) {
    return std::isalnum(static_cast<unsigned char>(c)) || c == '-' || c == '_' ||
           c == ':' || c == '.';
}
struct Xml {
    std::vector<Node> nodes{{}};
    explicit Xml(std::string_view input) {
        cap(input);
        size_t current = 0;
        for (size_t pos = 0; pos < input.size();) {
            if (input[pos] != '<') {
                size_t end = input.find('<', pos);
                if (end == input.npos) end = input.size();
                if (!current && !trim(input.substr(pos, end - pos)).empty())
                    throw Error("text outside MPD");
                if (current) nodes[current].text += xml_unescape(input.substr(pos, end - pos));
                pos = end;
                continue;
            }
            if (starts(input.substr(pos), "<!--")) {
                size_t end = input.find("-->", pos + 4);
                if (end == input.npos) throw Error("unterminated XML comment");
                pos = end + 3;
                continue;
            }
            if (starts(input.substr(pos), "<?")) {
                size_t end = input.find("?>", pos + 2);
                if (end == input.npos) throw Error("unterminated XML declaration");
                pos = end + 2;
                continue;
            }
            if (starts(input.substr(pos), "<!")) throw Error("XML DTD/CDATA is not supported");
            bool closing = starts(input.substr(pos), "</");
            pos += closing ? 2 : 1;
            size_t begin = pos;
            while (pos < input.size() && name_char(input[pos])) ++pos;
            if (begin == pos) throw Error("invalid XML tag");
            std::string name = local(input.substr(begin, pos - begin));
            if (closing) {
                while (pos < input.size() && std::isspace(static_cast<unsigned char>(input[pos])))
                    ++pos;
                if (pos == input.size() || input[pos++] != '>' || !current ||
                    nodes[current].name != name) throw Error("mismatched XML tag");
                current = nodes[current].parent;
                continue;
            }
            if (nodes.size() >= max_nodes) throw Error("MPD has too many XML elements");
            if (current) {
                size_t depth = 0;
                for (size_t p = current; p; p = nodes[p].parent)
                    if (++depth > 64) throw Error("MPD nesting exceeds limit");
            }
            Node node;
            node.name = name;
            node.parent = current;
            bool empty = false;
            for (;;) {
                while (pos < input.size() && std::isspace(static_cast<unsigned char>(input[pos])))
                    ++pos;
                if (pos == input.size()) throw Error("unterminated XML tag");
                if (input[pos] == '>') { ++pos; break; }
                if (input[pos] == '/' && pos + 1 < input.size() && input[pos + 1] == '>') {
                    pos += 2; empty = true; break;
                }
                begin = pos;
                while (pos < input.size() && name_char(input[pos])) ++pos;
                if (begin == pos) throw Error("invalid XML attribute");
                std::string key = local(input.substr(begin, pos - begin));
                while (pos < input.size() && std::isspace(static_cast<unsigned char>(input[pos])))
                    ++pos;
                if (pos == input.size() || input[pos++] != '=')
                    throw Error("invalid XML attribute assignment");
                while (pos < input.size() && std::isspace(static_cast<unsigned char>(input[pos])))
                    ++pos;
                if (pos == input.size() || (input[pos] != '"' && input[pos] != '\''))
                    throw Error("XML attribute must be quoted");
                char quote = input[pos++];
                size_t end = input.find(quote, pos);
                if (end == input.npos) throw Error("unterminated XML attribute");
                node.attrs[key] = xml_unescape(input.substr(pos, end - pos));
                pos = end + 1;
            }
            nodes.push_back(std::move(node));
            size_t index = nodes.size() - 1;
            nodes[current].children.push_back(index);
            if (!empty) current = index;
        }
        if (current || nodes[0].children.size() != 1 ||
            nodes[nodes[0].children[0]].name != "MPD")
            throw Error("invalid MPD root or unclosed XML");
    }
    size_t child(size_t parent, const std::string& name) const {
        for (size_t index : nodes[parent].children)
            if (nodes[index].name == name) return index;
        return 0;
    }
    std::string get(size_t index, const std::string& key) const {
        return attr(nodes[index].attrs, key);
    }
};
inline uint64_t get_number(const Xml& xml, size_t n, const std::string& key,
                           uint64_t fallback) {
    std::string value = xml.get(n, key);
    return value.empty() ? fallback : unsigned_number(value, key.c_str());
}
inline std::string base_url(const Xml& xml, size_t node, std::string base) {
    size_t index = xml.child(node, "BaseURL");
    if (index) {
        std::string value = trim(xml.nodes[index].text);
        if (!value.empty()) base = resolve_url(base, value);
    }
    return base;
}
inline ByteRange dash_range(std::string_view s) {
    size_t dash = s.find('-');
    if (dash == s.npos) throw Error("invalid DASH range");
    uint64_t a = unsigned_number(s.substr(0, dash), "DASH range start");
    uint64_t b = unsigned_number(s.substr(dash + 1), "DASH range end");
    if (b < a || b == std::numeric_limits<uint64_t>::max())
        throw Error("invalid DASH range end");
    return {a, b - a + 1, true};
}
inline double iso_seconds(const std::string& s) {
    if (!starts(s, "PT") || s.size() < 4) throw Error("unsupported DASH period duration");
    double seconds = 0;
    size_t pos = 2;
    while (pos < s.size()) {
        size_t end = pos;
        while (end < s.size() && (std::isdigit(static_cast<unsigned char>(s[end])) ||
                                   s[end] == '.')) ++end;
        if (end == pos || end == s.size()) throw Error("invalid DASH period duration");
        double n = 0;
        try { n = std::stod(s.substr(pos, end - pos)); }
        catch (const std::exception&) { throw Error("invalid DASH period duration"); }
        if (!std::isfinite(n)) throw Error("invalid DASH period duration");
        char unit = s[end];
        if (unit == 'H') seconds += n * 3600;
        else if (unit == 'M') seconds += n * 60;
        else if (unit == 'S') seconds += n;
        else throw Error("unsupported DASH period duration unit");
        pos = end + 1;
    }
    if (!std::isfinite(seconds) || seconds <= 0) throw Error("invalid DASH period duration");
    return seconds;
}
// Strict ISO8601 duration subset for the DASH live descriptor: PT[#H][#M][#S]
// in that order, each at most once, unsigned integer H/M, fractional seconds
// only in the S component ("PT1.5S", ".5" and comma decimals rejected).
// Days/weeks/months/years, signs, repeated or out-of-order units and any
// trailing garbage are rejected fail-closed. `what` prefixes the error.
inline double iso8601_subset_seconds(const std::string& s, const char* what,
                                     bool allow_zero) {
    auto fail = [&]() -> Error {
        return Error(std::string("unsupported ISO8601 duration for ") + what +
                     ": '" + s + "'");
    };
    if (!starts(s, "PT") || s.size() < 3) throw fail();
    long double total = 0;
    int last_rank = 0; // H=1, M=2, S=3: must strictly increase
    bool any = false;
    for (size_t pos = 2; pos < s.size();) {
        size_t begin = pos;
        while (pos < s.size() && std::isdigit(static_cast<unsigned char>(s[pos])))
            ++pos;
        if (pos == begin) throw fail();
        uint64_t whole = 0;
        try {
            whole = unsigned_number(std::string_view(s).substr(begin, pos - begin),
                                    what);
        } catch (const Error&) { throw fail(); }
        long double frac = 0;
        bool has_frac = false;
        if (pos < s.size() && s[pos] == '.') {
            has_frac = true;
            ++pos;
            size_t fbegin = pos;
            while (pos < s.size() &&
                   std::isdigit(static_cast<unsigned char>(s[pos]))) ++pos;
            if (pos == fbegin) throw fail();
            long double scale = 0.1L;
            for (size_t i = fbegin; i < pos; ++i) {
                frac += scale * static_cast<long double>(s[i] - '0');
                scale /= 10;
            }
        }
        if (pos >= s.size()) throw fail();
        char unit = s[pos++];
        int rank = 0;
        long double mult = 0;
        if (unit == 'H') { rank = 1; mult = 3600; }
        else if (unit == 'M') { rank = 2; mult = 60; }
        else if (unit == 'S') { rank = 3; mult = 1; }
        else throw fail();
        if (has_frac && unit != 'S') throw fail();
        if (rank <= last_rank) throw fail(); // repeated or out of order
        last_rank = rank;
        total += (static_cast<long double>(whole) + frac) * mult;
        any = true;
    }
    if (!any || !std::isfinite(static_cast<double>(total)) ||
        (!allow_zero && total <= 0))
        throw fail();
    return static_cast<double>(total);
}
inline constexpr double dash_update_period_max_seconds = 3600;
// minimumUpdatePeriod: strict subset above, bounded to [0, 3600] seconds
// (values above the bound are rejected, not silently clamped; the poll
// delay clamp is a separate, later step in DashLiveSession).
inline double dash_update_period_seconds(const std::string& s) {
    double value = iso8601_subset_seconds(s, "minimumUpdatePeriod", true);
    if (value > dash_update_period_max_seconds)
        throw Error("minimumUpdatePeriod exceeds 3600s bound: '" + s + "'");
    return value;
}
inline std::string render(std::string_view templ, uint64_t number, uint64_t time,
                          const std::string& id, uint64_t bandwidth) {
    std::string result;
    for (size_t i = 0; i < templ.size();) {
        if (templ[i] != '$') { result += templ[i++]; continue; }
        if (i + 1 < templ.size() && templ[i + 1] == '$') {
            result += '$'; i += 2; continue;
        }
        size_t end = templ.find('$', i + 1);
        if (end == templ.npos) throw Error("unclosed DASH template token");
        std::string token(templ.substr(i + 1, end - i - 1));
        size_t percent = token.find('%');
        std::string name = token.substr(0, percent);
        std::string value;
        if (name == "Number") value = std::to_string(number);
        else if (name == "Time") value = std::to_string(time);
        else if (name == "RepresentationID") value = id;
        else if (name == "Bandwidth") value = std::to_string(bandwidth);
        else throw Error("unsupported DASH template token");
        if (percent != token.npos) {
            std::string fmt = token.substr(percent);
            if (name == "RepresentationID" || fmt.size() < 4 || fmt.size() > 5 ||
                !starts(fmt, "%0") || fmt.back() != 'd')
                throw Error("unsupported DASH template format");
            uint64_t width = unsigned_number(
                std::string_view(fmt).substr(2, fmt.size() - 3), "DASH format width");
            if (!width || width > 16) throw Error("DASH template width exceeds limit");
            if (value.size() < width) value.insert(0, size_t(width - value.size()), '0');
        }
        result += value;
        i = end + 1;
        if (result.size() > 8192) throw Error("DASH template URL too long");
    }
    return result;
}
} // namespace detail

// Shared DASH parser. allow_dynamic_live=false is the legacy static-only
// parse_dash() contract (unchanged: type="dynamic" rejected). The live
// entry additionally parses the reload-descriptor attributes strictly
// (minimumUpdatePeriod subset/bound, Period start/duration subset) and
// rejects unknown MPD types; segment expansion/selection is identical.
inline DashPlan parse_dash_impl(std::string_view text, const std::string& base,
                                bool allow_dynamic_live,
                                unsigned max_height = 0) {
    detail::Xml xml(text);
    size_t root = xml.nodes[0].children[0];
    const std::string mpd_type = xml.get(root, "type");
    const bool is_dynamic = mpd_type == "dynamic";
    if (is_dynamic && !allow_dynamic_live)
        throw Error("dynamic DASH MPD requires a live reload scheduler");
    if (allow_dynamic_live && !mpd_type.empty() && mpd_type != "static" &&
        !is_dynamic)
        throw Error("unsupported MPD type for DASH live planning");
    size_t period = xml.child(root, "Period");
    if (!period) throw Error("MPD contains no Period");
    {
        // Multi-Period MPDs (ads/prerolls around the main content) are no
        // longer refused: the longest Period is selected. Span comes from
        // Period@duration when present, else consecutive Period@start
        // offsets (the last Period ends at mediaPresentationDuration).
        std::vector<size_t> all;
        for (size_t n : xml.nodes[root].children)
            if (xml.nodes[n].name == "Period") all.push_back(n);
        if (all.size() > 1 && allow_dynamic_live)
            throw Error("multi-Period DASH is not supported for live");
        if (all.size() > 1) {
            auto seconds = [](const std::string& value) -> double {
                if (value.empty()) return 0;
                try { return detail::iso_seconds(value); }
                catch (...) { return 0; } // unsupported subset: no span claim
            };
            auto span = [&](size_t index) -> double {
                double duration = seconds(xml.get(all[index], "duration"));
                if (duration > 0) return duration;
                double begin = seconds(xml.get(all[index], "start"));
                double end = index + 1 < all.size()
                    ? seconds(xml.get(all[index + 1], "start"))
                    : seconds(xml.get(root, "mediaPresentationDuration"));
                return end > begin ? end - begin : 0;
            };
            size_t chosen = all.front();
            double best_span = -1;
            for (size_t index = 0; index < all.size(); ++index) {
                double candidate = span(index);
                if (candidate > best_span) { best_span = candidate; chosen = all[index]; }
            }
            period = chosen;
        }
    }
    for (const auto& n : xml.nodes)
        if (n.name == "ContentProtection")
            throw Error("DRM-protected DASH is not supported");
    size_t adaptation = 0, best = 0, populated_sets = 0;
    size_t adaptation_any = 0, best_any = 0;
    uint64_t bandwidth = 0, bandwidth_any = 0;
    for (size_t a : xml.nodes[period].children) {
        if (xml.nodes[a].name != "AdaptationSet") continue;
        bool contains_representation = false;
        for (size_t r : xml.nodes[a].children) {
            if (xml.nodes[r].name != "Representation") continue;
            contains_representation = true;
            uint64_t bw = detail::get_number(xml, r, "bandwidth", 0);
            if (!best_any || bw > bandwidth_any) {
                best_any = r; adaptation_any = a; bandwidth_any = bw;
            }
            // height may sit on the Representation or be inherited from the
            // AdaptationSet; an unknown height never excludes a candidate.
            unsigned height = unsigned(detail::get_number(xml, r, "height", 0));
            if (!height) height = unsigned(detail::get_number(xml, a, "height", 0));
            bool within_cap = max_height == 0 || height == 0 || height <= max_height;
            if (within_cap && (!best || bw > bandwidth)) {
                best = r; adaptation = a; bandwidth = bw;
            }
        }
        if (contains_representation) ++populated_sets;
    }
    if (!best_any) throw Error("MPD contains no Representation");
    if (!best) { best = best_any; adaptation = adaptation_any; bandwidth = bandwidth_any; }
    if (populated_sets > 1)
        throw Error("DASH multiple AdaptationSets require A/V muxing");
    DashPlan plan;
    plan.representation_id = xml.get(best, "id");
    plan.bandwidth = bandwidth;
    plan.source_url = base;
    plan.live_snapshot = is_dynamic;
    {
        DashLiveDescriptor& d = plan.dash_live;
        d.live_snapshot = is_dynamic;
        d.complete = !is_dynamic; // explicit flag: type absent/static
        d.dynamic_mpd = is_dynamic;
        d.mpd_type = mpd_type;
        d.source_url = base;
        d.reload_url = is_dynamic ? base : std::string();
        d.representation_id = plan.representation_id;
        d.bandwidth = bandwidth;
        d.availability_start_time = xml.get(root, "availabilityStartTime");
        d.has_availability_start_time = !d.availability_start_time.empty();
        if (allow_dynamic_live) {
            const std::string mup = xml.get(root, "minimumUpdatePeriod");
            if (!mup.empty()) {
                d.update_period_seconds = detail::dash_update_period_seconds(mup);
                d.has_update_period = true;
            }
            const std::string pstart = xml.get(period, "start");
            if (!pstart.empty()) {
                d.period_start_seconds =
                    detail::iso8601_subset_seconds(pstart, "Period start", true);
                d.has_period_start = true;
            }
            const std::string pduration = xml.get(period, "duration");
            if (!pduration.empty()) {
                d.period_duration_seconds = detail::iso8601_subset_seconds(
                    pduration, "Period duration", false);
                d.has_period_duration = true;
            }
        }
    }
    std::string url = detail::base_url(xml, root, base);
    url = detail::base_url(xml, period, url);
    url = detail::base_url(xml, adaptation, url);
    url = detail::base_url(xml, best, url);
    // Whether any BaseURL-chain element actually named a resource. The
    // separate-file SegmentBase form below needs one: without it `url` is
    // still the MPD URL itself, not a media file.
    bool has_base_url_chain = false;
    for (size_t scope : {root, period, adaptation, best}) {
        size_t bu = xml.child(scope, "BaseURL");
        if (bu && !trim(xml.nodes[bu].text).empty()) has_base_url_chain = true;
    }
    size_t list = 0, templ = 0;
    for (size_t scope : {root, period, adaptation, best}) {
        size_t candidate_list = xml.child(scope, "SegmentList");
        size_t candidate_template = xml.child(scope, "SegmentTemplate");
        if (candidate_list || candidate_template) {
            list = candidate_list;
            templ = candidate_template;
        }
    }
    if (list && templ) throw Error("ambiguous DASH segment schemes");
    bool has_segment_base = false;
    for (size_t scope : {root, period, adaptation, best})
        if (xml.child(scope, "SegmentBase")) has_segment_base = true;
    if (has_segment_base && (list || templ))
        throw Error("ambiguous DASH segment schemes: SegmentBase cannot be "
                    "combined with SegmentList/SegmentTemplate");
    if (has_segment_base) {
        // Dynamic SegmentBase: byte offsets derived from the timeline
        // cannot be proven across sliding-window snapshots (dropped early
        // segments shift the cumulative cursor), so fail closed here even
        // on the live entry point instead of emitting wrong ranges.
        if (is_dynamic)
            throw Error("dynamic DASH SegmentBase is not supported: byte "
                        "ranges cannot be proven across sliding windows");
        // Deepest scope wins per field (root/period/adaptation/representation),
        // mirroring SegmentTemplate field/timeline inheritance above and the
        // SegmentList Initialization inheritance below.
        size_t base_init = 0, base_timeline = 0;
        std::string index_range;
        for (size_t scope : {root, period, adaptation, best}) {
            size_t sb = xml.child(scope, "SegmentBase");
            if (!sb) continue;
            size_t init_node = xml.child(sb, "Initialization");
            if (init_node) {
                base_init = init_node;
                if (!xml.get(init_node, "indexRange").empty())
                    index_range = xml.get(init_node, "indexRange");
            }
            if (!xml.get(sb, "indexRange").empty())
                index_range = xml.get(sb, "indexRange");
            size_t tl = xml.child(sb, "SegmentTimeline");
            if (tl) base_timeline = tl;
        }
        if (!base_timeline)
            throw Error("DASH SegmentBase requires a SegmentTimeline with "
                        "byte lengths (index-only SegmentBase is unsupported "
                        "without fetching/parsing the index)");
        if (index_range.empty())
            throw Error("DASH SegmentBase requires indexRange on SegmentBase "
                        "or its Initialization");
        ByteRange index_br = detail::dash_range(index_range);
        if (!index_br.length) throw Error("DASH SegmentBase indexRange has zero length");
        std::string media_url = url;
        std::optional<Resource> base_resource;
        std::optional<ByteRange> base_init_range;
        // Separate-file form (see header comment): Initialization without
        // @range -- the init segment is the whole resource at @sourceURL,
        // and media ranges live on the distinct BaseURL-chain resource.
        bool separate_init = false;
        auto path_is_directory = [](const std::string& u) {
            std::string path = u.substr(0, u.find_first_of("?#"));
            return !path.empty() && path.back() == '/';
        };
        if (base_init) {
            std::string ref = xml.get(base_init, "sourceURL");
            std::string r = xml.get(base_init, "range");
            if (!r.empty()) {
                // Single-file form (unchanged): @sourceURL, when present,
                // names the one file holding init, index, and media.
                if (!ref.empty()) media_url = resolve_url(url, ref);
                ByteRange br = detail::dash_range(r);
                if (!br.length) throw Error("DASH SegmentBase Initialization range has zero length");
                base_init_range = br;
                base_resource = Resource{media_url, br};
            } else {
                // Separate-file form. All its rejections keep the legacy
                // "Initialization requires @range" wording: @range is
                // required unless this distinct-resource shape is proven.
                const char* shape =
                    "DASH SegmentBase Initialization requires @range for "
                    "single-file planning, or a distinct @sourceURL plus a "
                    "BaseURL-identified media resource for separate-file "
                    "planning";
                if (ref.empty()) throw Error(shape);
                std::string init_url = resolve_url(url, ref);
                if (!has_base_url_chain || path_is_directory(media_url) ||
                    path_is_directory(init_url) || init_url == media_url)
                    throw Error(shape);
                separate_init = true;
                base_resource = Resource{init_url, {}}; // whole file, no Range
            }
        }
        auto overlaps = [](const ByteRange& a, const ByteRange& b) {
            return a.present && b.present &&
                   a.offset < add(b.offset, b.length) &&
                   b.offset < add(a.offset, a.length);
        };
        if (base_init_range && overlaps(*base_init_range, index_br))
            throw Error("DASH SegmentBase indexRange overlaps the Initialization range");
        // Media cursor anchor on the media file: end of the init range
        // (single-file) or file offset 0 / indexRange end (separate-file
        // and no-init), skipping an indexRange sitting exactly at the
        // anchor (the usual [init][sidx][media...] / [sidx][media...]
        // layouts). Separate-file implicit starts away from offset 0 are
        // rejected in the timeline loop below: unprovable without sidx.
        uint64_t cursor = base_init_range
            ? add(base_init_range->offset, base_init_range->length) : 0;
        if (index_br.offset == cursor)
            cursor = add(index_br.offset, index_br.length);
        bool have_t = false;
        uint64_t expected_t = 0;
        for (size_t entry : xml.nodes[base_timeline].children) {
            if (xml.nodes[entry].name != "S") continue;
            if (xml.get(entry, "r").find('-') != std::string::npos)
                throw Error("open-ended DASH SegmentTimeline is not supported");
            uint64_t repeat = detail::get_number(xml, entry, "r", 0);
            if (repeat >= max_segments ||
                plan.segments.size() + repeat + 1 > max_segments)
                throw Error("DASH SegmentTimeline exceeds segment limit");
            std::string explicit_range = xml.get(entry, "range");
            if (explicit_range.empty())
                explicit_range = xml.get(entry, "mediaRange");
            std::optional<ByteRange> explicit_br;
            if (!explicit_range.empty()) explicit_br = detail::dash_range(explicit_range);
            uint64_t d = detail::get_number(xml, entry, "d", 0);
            uint64_t seg_len = 0;
            if (explicit_br) {
                if (!explicit_br->length)
                    throw Error("DASH SegmentBase timeline range has zero length");
                if (d && d != explicit_br->length)
                    throw Error("DASH SegmentBase timeline @d does not match its explicit range length");
                seg_len = explicit_br->length;
            } else {
                if (!d)
                    throw Error("DASH SegmentBase timeline entry has no byte length (@d)");
                seg_len = d;
            }
            // Separate-file form, bare-@d first segment: only an
            // indexRange at media offset 0 proves the start (cursor is
            // already index_end there). With the index elsewhere the
            // bytes before it cannot be classified without parsing the
            // sidx, so explicit ranges are required (fail-closed).
            if (separate_init && plan.segments.empty() && !explicit_br &&
                index_br.offset != 0)
                throw Error("DASH SegmentBase separate-file timeline requires an "
                            "explicit @range/@mediaRange to prove the media start "
                            "offset when indexRange does not start at offset 0");
            std::string t_str = xml.get(entry, "t");
            if (!t_str.empty()) {
                uint64_t t = unsigned_number(t_str, "DASH timeline time");
                if (have_t && t != expected_t)
                    throw Error("DASH SegmentBase timeline is out of order or overlapping");
                expected_t = t;
                have_t = true;
            }
            for (uint64_t i = 0; i <= repeat; ++i) {
                ByteRange br{cursor, seg_len, true};
                if (explicit_br) {
                    // Single-file/no-init: the explicit range must sit on
                    // the cursor (unchanged). Separate-file first segment
                    // may instead anchor at media offset 0 or exactly at
                    // indexRange end -- its own declared offset proves the
                    // start (e.g. [styp][sidx][media...] with indexRange
                    // not at 0); later segments must stay contiguous.
                    bool anchored = explicit_br->offset == cursor ||
                        (separate_init && plan.segments.empty() && i == 0 &&
                         (explicit_br->offset == 0 ||
                          explicit_br->offset ==
                              add(index_br.offset, index_br.length)));
                    if (i > 0 || !anchored)
                        throw Error("DASH SegmentBase timeline range is overlapping, out of order, or non-contiguous");
                    br = *explicit_br;
                }
                cursor = add(br.offset, br.length);
                Segment seg;
                seg.sequence = plan.segments.size();
                seg.media.url = media_url;
                seg.media.range = br;
                seg.init = base_resource;
                // key/init_key stay clear: DASH encryption/DRM is rejected
                // by the ContentProtection scan / validate_manifest_plan.
                plan.segments.push_back(std::move(seg));
                if (have_t) expected_t = add(expected_t, seg_len);
            }
        }
        if (plan.segments.empty())
            throw Error("DASH SegmentBase SegmentTimeline is empty");
        for (const Segment& seg : plan.segments) {
            if (overlaps(index_br, seg.media.range))
                throw Error("DASH SegmentBase indexRange overlaps a media range");
            if (base_init_range && overlaps(*base_init_range, seg.media.range))
                throw Error("DASH SegmentBase media range overlaps the Initialization range");
        }
        plan.dash_live.has_segments = true;
        plan.dash_live.segment_count = plan.segments.size();
        return plan;
    }
    auto init_resource = [&](size_t node, const std::string& field,
                             const std::string& range_field) -> std::optional<Resource> {
        if (!node) return std::nullopt;
        std::string ref = xml.get(node, field);
        if (ref.empty()) throw Error("DASH initialization URL is missing");
        Resource resource{resolve_url(url, ref), {}};
        std::string r = xml.get(node, range_field);
        if (!r.empty()) resource.range = detail::dash_range(r);
        return resource;
    };
    if (list) {
        size_t init = 0;
        for (size_t scope : {root, period, adaptation, best}) {
            size_t scoped_list = xml.child(scope, "SegmentList");
            if (scoped_list && xml.child(scoped_list, "Initialization"))
                init = xml.child(scoped_list, "Initialization");
        }
        auto resource = init_resource(init, "sourceURL", "range");
        for (size_t entry : xml.nodes[list].children) {
            if (xml.nodes[entry].name != "SegmentURL") continue;
            std::string media = xml.get(entry, "media");
            if (media.empty()) throw Error("DASH SegmentURL has no media URL");
            Segment seg;
            seg.media.url = resolve_url(url, media);
            std::string range = xml.get(entry, "mediaRange");
            if (!range.empty()) seg.media.range = detail::dash_range(range);
            seg.init = resource;
            plan.segments.push_back(std::move(seg));
            if (plan.segments.size() > max_segments) throw Error("too many DASH segments");
        }
        if (!plan.segments.empty()) {
            plan.dash_live.has_segments = true;
            plan.dash_live.segment_count = plan.segments.size();
            return plan;
        }
        throw Error("DASH SegmentList contains no SegmentURL");
    }
    if (!templ) throw Error("DASH SegmentBase or unknown segment scheme is unsupported");
    // Representation-level templates can override individual inherited fields.
    std::vector<size_t> scopes{root, period, adaptation, best};
    auto field = [&](const std::string& name) {
        std::string value;
        for (size_t scope : scopes) {
            size_t t = xml.child(scope, "SegmentTemplate");
            if (t && !xml.get(t, name).empty()) value = xml.get(t, name);
        }
        return value;
    };
    std::string media = field("media");
    if (media.empty()) throw Error("DASH SegmentTemplate has no media URL");
    uint64_t start = field("startNumber").empty() ? 1 :
        unsigned_number(field("startNumber"), "DASH startNumber");
    uint64_t timescale = field("timescale").empty() ? 1 :
        unsigned_number(field("timescale"), "DASH timescale");
    if (!timescale) throw Error("DASH timescale is zero");
    uint64_t duration = field("duration").empty() ? 0 :
        unsigned_number(field("duration"), "DASH duration");
    size_t timeline = 0;
    for (size_t scope : scopes) {
        size_t t = xml.child(scope, "SegmentTemplate");
        size_t child = t ? xml.child(t, "SegmentTimeline") : 0;
        if (child) timeline = child;
    }
    std::vector<uint64_t> times;
    if (timeline) {
        uint64_t current = 0;
        for (size_t entry : xml.nodes[timeline].children) {
            if (xml.nodes[entry].name != "S") continue;
            if (xml.get(entry, "r").find('-') != std::string::npos)
                throw Error("open-ended DASH SegmentTimeline is not supported");
            uint64_t repeat = detail::get_number(xml, entry, "r", 0);
            uint64_t d = detail::get_number(xml, entry, "d", 0);
            if (!d) throw Error("DASH SegmentTimeline entry has no duration");
            if (!xml.get(entry, "t").empty())
                current = unsigned_number(xml.get(entry, "t"), "DASH timeline time");
            if (repeat >= max_segments || times.size() + repeat + 1 > max_segments)
                throw Error("DASH SegmentTimeline exceeds segment limit");
            for (uint64_t i = 0; i <= repeat; ++i) {
                times.push_back(current);
                current = add(current, d);
            }
        }
    } else {
        if (!duration) throw Error("DASH template needs a timeline or duration");
        std::string span = xml.get(period, "duration");
        if (span.empty()) span = xml.get(root, "mediaPresentationDuration");
        if (span.empty()) throw Error("DASH template has no bounded period duration");
        long double count = std::ceil(static_cast<long double>(
            detail::iso_seconds(span)) * timescale / duration);
        if (!std::isfinite(count) || count < 1 || count > max_segments)
            throw Error("DASH duration exceeds segment limit");
        for (uint64_t i = 0; i < uint64_t(count); ++i) {
            if (i && duration > std::numeric_limits<uint64_t>::max() / i)
                throw Error("DASH segment time overflow");
            times.push_back(i * duration);
        }
    }
    if (times.empty()) throw Error("DASH SegmentTimeline is empty");
    std::string init = field("initialization");
    std::optional<Resource> resource;
    if (!init.empty()) {
        if (init.find("$Number") != init.npos || init.find("$Time") != init.npos)
            throw Error("per-segment DASH initialization templates are unsupported");
        resource = Resource{resolve_url(url, detail::render(init, start, times.front(),
                           plan.representation_id, bandwidth)), {}};
    }
    for (size_t i = 0; i < times.size(); ++i) {
        Segment seg;
        seg.sequence = add(start, i);
        seg.media.url = resolve_url(url, detail::render(media, seg.sequence, times[i],
                                    plan.representation_id, bandwidth));
        seg.init = resource;
        plan.segments.push_back(std::move(seg));
    }
    plan.dash_live.has_segments = !plan.segments.empty();
    plan.dash_live.segment_count = plan.segments.size();
    return plan;
}
// Legacy static-only entry: dynamic MPDs still fail closed here.
inline DashPlan parse_dash(std::string_view text, const std::string& base,
                           unsigned max_height = 0) {
    return parse_dash_impl(text, base, false, max_height);
}
// Live entry: dynamic (and static) MPDs, with the strict DashLiveDescriptor
// parsing described on DashLiveDescriptor. Segment expansion and
// Representation selection are exactly parse_dash()'s.
inline DashPlan parse_dash_live(std::string_view text, const std::string& base,
                                unsigned max_height = 0) {
    return parse_dash_impl(text, base, true, max_height);
}

// fetch(url) must return {manifest_text, final_redirected_url}. Keep the
// caller's headers, cookies, limits, cancellation, and redirect policy in
// that callback. The initial manifest is already fetched by the caller.
template <typename Fetch>
ManifestPlan plan_manifest(std::string text, std::string final_url, Fetch fetch,
                           unsigned max_height = 0) {
    for (size_t depth = 0; depth < 4; ++depth) {
        cap(text);
        // Validate the supplied final URL before resolving any child URI.
        resolve_url(final_url, ".");
        std::string leading = trim(text);
        if (starts(leading, "\xef\xbb\xbf")) leading.erase(0, 3);
        if (!leading.empty() && leading[0] == '<') {
            DashPlan dash = parse_dash(text, final_url, max_height);
            ManifestPlan plan;
            plan.kind = "dash";
            plan.source_url = final_url;
            plan.live_snapshot = false;
            plan.segments = std::move(dash.segments);
            plan.end_list = true; // static (dynamic rejected in parse_dash)
            plan.complete = true;
            plan.live.end_list = true;
            plan.live.playlist_url = final_url;
            plan.live.has_segments = !plan.segments.empty();
            plan.representation_id = dash.representation_id;
            plan.bandwidth = dash.bandwidth;
            plan.dash_live = dash.dash_live;
            return plan;
        }
        HlsPlaylist hls = parse_hls(text, final_url);
        if (!hls.master) {
            ManifestPlan plan;
            plan.kind = "hls";
            plan.source_url = final_url;
            plan.live_snapshot = !hls.end_list;
            plan.live = live_reload_descriptor(hls, final_url);
            plan.segments = std::move(hls.segments);
            plan.end_list = hls.end_list;
            plan.complete = hls.end_list;
            return plan;
        }
        std::string requested = select_variant(hls, max_height).url;
        auto response = fetch(requested);
        text = std::move(response.first);
        final_url = response.second.empty() ? requested : std::move(response.second);
    }
    throw Error("HLS master playlist nesting exceeds limit");
}

// Fail-closed validation for executor use, including hand-built plans that
// bypassed parse_hls/parse_dash: no DRM-marked keys, no encrypted DASH,
// no empty media URLs, no unresolved/zero byte ranges, and (via iv
// resolution below) no encrypted map without an explicit IV.
inline void validate_manifest_plan(const ManifestPlan& plan) {
    if (plan.kind != "hls" && plan.kind != "dash")
        throw Error("unsupported manifest kind for assembly");
    if (plan.segments.empty()) throw Error("manifest contains no media segments");
    if (plan.source_url.empty()) throw Error("manifest has no source URL");
    for (const Segment& seg : plan.segments) {
        check_url_bytes(seg.media.url);
        if (seg.media.url.empty()) throw Error("segment has no media URL");
        if (seg.media.range.present && !seg.media.range.length)
            throw Error("segment byte range has zero length");
        auto check_key = [&](const Key& key, bool initialization) {
            if (key.uri.empty()) return;
            check_url_bytes(key.uri);
            if (drm_marker(key.uri))
                throw Error("DRM-protected key URI is not supported");
            if (plan.kind == "dash")
                throw Error("encrypted/DRM DASH is not supported");
            if (initialization && !key.explicit_iv)
                throw Error("encrypted HLS map requires an explicit IV");
        };
        check_key(seg.key, false);
        check_key(seg.init_key, true);
        if (seg.init) {
            check_url_bytes(seg.init->url);
            if (seg.init->url.empty()) throw Error("init/map has no URL");
            if (seg.init->range.present && !seg.init->range.length)
                throw Error("init/map byte range has zero length");
        }
    }
    if ((plan.live_snapshot || plan.live.live_snapshot) && plan.complete)
        throw Error("live snapshot must not be marked complete");
    if (plan.dash_live.live_snapshot && plan.dash_live.complete)
        throw Error("DASH live descriptor both live and complete");
    if (plan.dash_live.dynamic_mpd && plan.dash_live.complete)
        throw Error("dynamic DASH snapshot marked complete");
}

// Resolve one fetch step's IV at plan time. Encrypted media: explicit IV
// or media-sequence-derived. Encrypted init: explicit IV only (enforced
// during parsing/validation). Clear items need no IV (zeroed).
inline AssemblyItem to_assembly_item(const FetchItem& item) {
    AssemblyItem out;
    out.resource = item.resource;
    out.key = item.key;
    out.sequence = item.sequence;
    out.initialization = item.initialization;
    if (!item.key.uri.empty()) out.iv = iv_for(item); // throws for bare-IV init
    return out;
}

// Convert a (validated) ManifestPlan into the executable assembly plan.
// Init/map resources are emitted before the first segment needing a new
// init (URL, range, or init-time key changed), then media in order; every
// item keeps its own key + resolved IV, so HLS key rotation is preserved
// per segment rather than collapsed to one global key.
inline AssemblyPlan to_assembly_plan(const ManifestPlan& plan) {
    validate_manifest_plan(plan);
    AssemblyPlan out;
    out.kind = plan.kind;
    out.source_url = plan.source_url;
    out.live_snapshot = plan.live_snapshot;
    out.end_list = plan.live_snapshot ? false : plan.end_list;
    // Static DASH is end-list/complete; a dynamic DASH snapshot (live
    // entry point only) is neither. Hand-built static-dash plans keep the
    // historical end_list=true default via the !dynamic branch.
    if (plan.kind == "dash")
        out.end_list = !out.live_snapshot && !plan.dash_live.dynamic_mpd;
    out.complete = !out.live_snapshot && out.end_list;
    out.segments = plan.segments;
    out.representation_id = plan.representation_id;
    out.bandwidth = plan.bandwidth;
    out.live = plan.live;
    out.dash_live = plan.dash_live;
    if (out.live.playlist_url.empty()) { // hand-built plan: synthesize
        out.live.playlist_url = plan.source_url;
        out.live.live_snapshot = out.live_snapshot;
        out.live.end_list = out.end_list;
        out.live.reload_url = out.live_snapshot ? plan.source_url : std::string();
        out.live.has_segments = true;
        if (plan.kind == "hls") {
            out.live.media_sequence = plan.segments.front().sequence;
            out.live.first_sequence = plan.segments.front().sequence;
            out.live.last_sequence = plan.segments.back().sequence;
            out.live.next_sequence = add(out.live.last_sequence, 1);
        }
    }
    if (out.live_snapshot && out.live.reload_url.empty())
        out.live.reload_url = out.live.playlist_url;
    if (!out.live_snapshot) out.live.reload_url.clear();
    for (const FetchItem& item : assembly_order(plan.segments))
        out.fetches.push_back(to_assembly_item(item));
    if (out.fetches.empty()) throw Error("assembly plan has no fetches");
    return out;
}

// Full pipeline: parse (following HLS master variants via fetch) and
// freeze into an executable AssemblyPlan. Throws media_parity::Error on
// DRM, dynamic DASH, or any unsupported construct -- fail closed.
template <typename Fetch>
AssemblyPlan build_assembly_plan(std::string text, std::string final_url,
                                 Fetch fetch, unsigned max_height = 0) {
    return to_assembly_plan(plan_manifest(std::move(text),
                                          std::move(final_url), fetch,
                                          max_height));
}

// DASH live entry point (least-invasive split: build_assembly_plan above
// is untouched and still rejects dynamic MPDs). Parses one MPD snapshot --
// dynamic or static -- into an executable AssemblyPlan carrying a
// populated DashLiveDescriptor: a dynamic snapshot has live_snapshot=true,
// complete=false, end_list=false and reload_url=final_url; a static one is
// complete. No fetch callback: DASH has no master/variant indirection, and
// the caller refetches reload_url itself (preserving job headers) between
// DashLiveSession polls, exactly like the HLS live loop in main.cpp.
inline AssemblyPlan build_dash_live_plan(std::string text,
                                         std::string final_url) {
    DashPlan dash = parse_dash_live(text, final_url);
    ManifestPlan plan;
    plan.kind = "dash";
    plan.source_url = final_url;
    plan.live_snapshot = dash.live_snapshot;
    plan.segments = std::move(dash.segments);
    plan.end_list = !dash.live_snapshot;
    plan.complete = !dash.live_snapshot;
    plan.live.end_list = !dash.live_snapshot;
    plan.live.live_snapshot = dash.live_snapshot;
    plan.live.playlist_url = final_url;
    plan.live.reload_url = dash.live_snapshot ? final_url : std::string();
    plan.live.has_segments = dash.dash_live.has_segments;
    plan.representation_id = dash.representation_id;
    plan.bandwidth = dash.bandwidth;
    plan.dash_live = dash.dash_live;
    return to_assembly_plan(plan);
}

// Live reload dedupe: segments of a later snapshot whose media sequence is
// strictly greater than `last_seen`. Throws on a sliding-window gap (the
// first fresh sequence jumps past last_seen+1), which would silently drop
// media if the caller simply appended. With no last_seen, returns all.
// Callers pass a fresh AssemblyPlan's `segments` (keys/init preserved) and
// append to_assembly_plan-equivalent fetches for exactly these segments.
inline std::vector<Segment> new_live_segments(
        const std::vector<Segment>& fresh,
        const std::optional<uint64_t>& last_seen) {
    if (!last_seen) return fresh;
    std::vector<Segment> out;
    for (const Segment& seg : fresh)
        if (seg.sequence > *last_seen) out.push_back(seg);
    if (!out.empty() && fresh.front().sequence > add(*last_seen, 1) &&
        out.front().sequence > add(*last_seen, 1))
        throw Error("live playlist gap: media sequence jumped");
    return out;
}

// ---------------------------------------------------------------------------
// LiveSession: a pure (no fetch/IO) reload planner on top of AssemblyPlan /
// ManifestPlan snapshots. The caller fetches each snapshot (starting with
// plan.live.reload_url, preserving its own headers/redirects), calls
// ingest(), executes the returned fetches in order, and sleeps
// next_poll_delay_seconds() -- interruptibly, via its own stop flag --
// before the next poll. A throwing ingest never mutates the session, so a
// caller may retry or abort deterministically.
//
// Fail-closed (media_parity::Error): ingest after completion, non-HLS
// plans, invalid/DRM/encrypted-init-without-explicit-IV segments (via
// validate_manifest_plan), non-contiguous in-snapshot sequences, fetches
// inconsistent with segments, a sliding-window gap (first fresh sequence
// past last_emitted+1), a regressing snapshot (last sequence, or first
// sequence, moving backwards), and overlapping duplicates whose media
// URL/range, key, or init identity differs from what was emitted.
// A duplicate snapshot (same window) is NOT an error: it emits nothing.
// Per-item keys and resolved IVs (explicit, or media-sequence-derived via
// iv_for/to_assembly_item) are carried through unchanged, so key rotation
// and IV continuity survive reload boundaries.
inline constexpr uint64_t live_poll_delay_min_seconds = 1;
inline constexpr uint64_t live_poll_delay_max_seconds = 30;
inline constexpr uint64_t live_poll_delay_default_seconds = 2;

// Bounded poll delay: the snapshot target duration clamped to [1, 30]s.
// Zero/absent target duration falls back to the default; a completed
// session never polls again (0).
inline uint64_t live_poll_delay_seconds(bool has_target_duration,
                                        uint64_t target_duration,
                                        bool complete = false) {
    if (complete) return 0;
    if (!has_target_duration || !target_duration)
        return live_poll_delay_default_seconds;
    return std::clamp(target_duration, live_poll_delay_min_seconds,
                      live_poll_delay_max_seconds);
}
// Identity of one init/map resource as emitted: URL + byte range + the
// key active at the #EXT-X-MAP (URI, IV bytes and explicit-IV flag).
struct LiveInitIdentity {
    bool present = false; // false: the segment has no init/map at all
    std::string url;
    ByteRange range{};
    std::string key_uri; // empty iff the init is clear
    std::array<uint8_t, 16> key_iv{};
    bool key_explicit_iv = false;
    bool operator==(const LiveInitIdentity& other) const {
        return present == other.present && url == other.url &&
               range.present == other.range.present &&
               range.offset == other.range.offset &&
               range.length == other.range.length &&
               key_uri == other.key_uri && key_iv == other.key_iv &&
               key_explicit_iv == other.key_explicit_iv;
    }
    bool operator!=(const LiveInitIdentity& other) const {
        return !(*this == other);
    }
};
// Result of one successful ingest: exactly the new fetches to execute-now,
// in assembly order (a changed init precedes the first media needing it).
struct LiveIngest {
    std::vector<AssemblyItem> fetches;
    std::vector<Segment> segments; // the new media segments emitted
    bool complete = false; // session completed by this ingest (#EXT-X-ENDLIST)
    bool end_list = false;
    bool live_snapshot = false; // this snapshot was still live (not complete)
    bool duplicate_snapshot = false; // no new segments (exact re-poll)
    uint64_t snapshot_count = 0; // session count after this ingest
    std::optional<uint64_t> last_emitted_sequence;
    uint64_t poll_delay_seconds = 0; // 0 iff complete: do not poll again
    std::string reload_url; // final URL to poll next; empty iff complete
    bool has_new_segments() const { return !segments.empty(); }
};

namespace detail {
inline LiveInitIdentity live_init_identity(const Segment& segment) {
    LiveInitIdentity out;
    if (!segment.init) return out;
    out.present = true;
    out.url = segment.init->url;
    out.range = segment.init->range;
    out.key_uri = segment.init_key.uri;
    out.key_iv = segment.init_key.iv;
    out.key_explicit_iv = segment.init_key.explicit_iv;
    return out;
}
struct LiveSegmentIdentity {
    std::string media_url;
    ByteRange media_range{};
    std::string key_uri;
    std::array<uint8_t, 16> key_iv{};
    bool key_explicit_iv = false;
    LiveInitIdentity init{};
    bool operator==(const LiveSegmentIdentity& o) const {
        return media_url == o.media_url &&
               media_range.present == o.media_range.present &&
               media_range.offset == o.media_range.offset &&
               media_range.length == o.media_range.length &&
               key_uri == o.key_uri && key_iv == o.key_iv &&
               key_explicit_iv == o.key_explicit_iv && init == o.init;
    }
    bool operator!=(const LiveSegmentIdentity& o) const { return !(*this == o); }
};
inline LiveSegmentIdentity live_segment_identity(const Segment& segment) {
    LiveSegmentIdentity out;
    out.media_url = segment.media.url;
    out.media_range = segment.media.range;
    out.key_uri = segment.key.uri;
    out.key_iv = segment.key.iv;
    out.key_explicit_iv = segment.key.explicit_iv;
    out.init = live_init_identity(segment);
    return out;
}
} // namespace detail

struct LiveSession {
    bool started = false;
    bool complete = false;
    bool end_list = false;
    std::optional<uint64_t> last_emitted_sequence;
    std::optional<uint64_t> first_emitted_sequence;
    // Last init fetch actually emitted to the output, and the init active
    // for the last emitted segment (nullopt when that segment has no init).
    std::optional<LiveInitIdentity> last_emitted_init;
    std::optional<LiveInitIdentity> active_init;
    std::string playlist_url; // final URL of the latest snapshot
    std::string reload_url; // empty iff complete (or not started)
    uint64_t snapshot_count = 0; // successful ingests, duplicates included
    uint64_t target_duration = 0; // last advertised target duration, if any
    bool has_target_duration = false;
    std::optional<uint64_t> last_snapshot_first_sequence;

    bool is_complete() const { return complete; }
    uint64_t next_poll_delay_seconds() const {
        return live_poll_delay_seconds(has_target_duration, target_duration,
                                       complete);
    }

    // Ingest a ManifestPlan snapshot (converted and validated via
    // to_assembly_plan, which enforces the encrypted-init explicit-IV rule).
    LiveIngest ingest(const ManifestPlan& fresh) {
        return ingest(to_assembly_plan(fresh));
    }

    LiveIngest ingest(const AssemblyPlan& fresh) {
        if (complete)
            throw Error("live session already complete: reload of a completed session");
        if (fresh.kind != "hls")
            throw Error("live session only supports HLS snapshots");
        // Reuse manifest validation (DRM keys, empty/zero ranges, encrypted
        // init without explicit IV, live-marked-complete) on the segments.
        {
            ManifestPlan check;
            check.kind = fresh.kind;
            check.source_url = fresh.source_url;
            check.live_snapshot = fresh.live_snapshot;
            check.segments = fresh.segments;
            check.end_list = fresh.end_list;
            check.complete = fresh.complete;
            check.live = fresh.live;
            check.representation_id = fresh.representation_id;
            check.bandwidth = fresh.bandwidth;
            validate_manifest_plan(check);
        }
        const std::vector<Segment>& segs = fresh.segments; // non-empty: validated
        for (size_t i = 1; i < segs.size(); ++i)
            if (segs[i].sequence != add(segs[i - 1].sequence, 1))
                throw Error("live snapshot has non-contiguous media sequences");
        const uint64_t fresh_first = segs.front().sequence;
        const uint64_t fresh_last = segs.back().sequence;
        const bool populated = fresh.live.has_segments;
        if (populated &&
            (fresh.live.first_sequence != fresh_first ||
             fresh.live.last_sequence != fresh_last ||
             fresh.live.next_sequence != add(fresh_last, 1) ||
             fresh.live.media_sequence != fresh_first))
            throw Error("live reload descriptor inconsistent with segments");
        const bool eff_end_list =
            fresh.end_list || (populated && fresh.live.end_list);
        const bool eff_live =
            fresh.live_snapshot || (populated && fresh.live.live_snapshot);
        if (eff_end_list && eff_live)
            throw Error("live snapshot both live and end-list");
        if (fresh.complete && !eff_end_list)
            throw Error("live snapshot marked complete without end-list");
        const bool eff_complete = eff_end_list && !eff_live;

        // Expected fetches derived from the segments; a plan carrying its
        // own fetches must match them exactly (per-item key/IV preserved).
        std::vector<AssemblyItem> derived;
        for (const FetchItem& item : assembly_order(segs))
            derived.push_back(to_assembly_item(item));
        if (!fresh.fetches.empty()) {
            bool same = fresh.fetches.size() == derived.size();
            for (size_t i = 0; same && i < derived.size(); ++i) {
                const AssemblyItem& a = fresh.fetches[i];
                const AssemblyItem& b = derived[i];
                same = a.initialization == b.initialization &&
                       a.sequence == b.sequence && a.iv == b.iv &&
                       a.resource.url == b.resource.url &&
                       a.resource.range.present == b.resource.range.present &&
                       a.resource.range.offset == b.resource.range.offset &&
                       a.resource.range.length == b.resource.range.length &&
                       a.key.uri == b.key.uri && a.key.iv == b.key.iv &&
                       a.key.explicit_iv == b.key.explicit_iv;
            }
            if (!same)
                throw Error("live assembly fetches inconsistent with segments");
        }

        const bool has_last = started && last_emitted_sequence.has_value();
        const uint64_t last_emitted = has_last ? *last_emitted_sequence : 0;
        if (has_last) {
            if (fresh_last < last_emitted)
                throw Error("live snapshot regressed: last sequence went backwards");
            if (last_snapshot_first_sequence &&
                fresh_first < *last_snapshot_first_sequence)
                throw Error("live snapshot regressed: first sequence went backwards");
            if (fresh_first > add(last_emitted, 1))
                throw Error("live playlist gap: media sequence jumped");
        }
        auto is_new = [&](uint64_t sequence) {
            return !has_last || sequence > last_emitted;
        };
        // Overlapping segments must be byte-identical to what was emitted.
        for (const Segment& seg : segs) {
            if (is_new(seg.sequence)) continue;
            auto found = emitted_segments_.find(seg.sequence);
            if (found == emitted_segments_.end() ||
                found->second != detail::live_segment_identity(seg))
                throw Error("live overlapping duplicate segment is inconsistent");
        }

        // Sweep derived fetches in order. `running_active` is the init
        // active just before the next segment: the previous session's
        // active init initially, then each processed segment's init. An
        // init fetch for a new segment is emitted only when it differs
        // from running_active -- unchanged inits are suppressed across
        // reloads, changed inits re-emitted before their first media.
        LiveIngest out;
        std::optional<LiveInitIdentity> running_active =
            started ? active_init : std::nullopt;
        std::optional<LiveInitIdentity> running_emitted_init = last_emitted_init;
        size_t seg_index = 0;
        for (const AssemblyItem& item : derived) {
            if (seg_index >= segs.size())
                throw Error("live assembly fetches inconsistent with segments");
            const Segment& seg = segs[seg_index];
            if (seg.sequence != item.sequence)
                throw Error("live assembly fetches inconsistent with segments");
            LiveInitIdentity seg_init = detail::live_init_identity(seg);
            if (item.initialization) {
                if (is_new(seg.sequence) &&
                    !(running_active && *running_active == seg_init)) {
                    out.fetches.push_back(item);
                    running_emitted_init = seg_init;
                }
            } else {
                if (is_new(seg.sequence)) {
                    out.fetches.push_back(item);
                    out.segments.push_back(seg);
                }
                running_active =
                    seg.init ? std::optional<LiveInitIdentity>(seg_init)
                             : std::nullopt;
                ++seg_index;
            }
        }
        if (seg_index != segs.size())
            throw Error("live assembly fetches inconsistent with segments");

        // Commit (all validation above is side-effect free).
        std::map<uint64_t, detail::LiveSegmentIdentity> new_emitted =
            emitted_segments_;
        for (const Segment& seg : segs)
            new_emitted[seg.sequence] = detail::live_segment_identity(seg);
        while (!new_emitted.empty() &&
               new_emitted.begin()->first < fresh_first)
            new_emitted.erase(new_emitted.begin());

        started = true;
        complete = eff_complete;
        end_list = eff_end_list;
        ++snapshot_count;
        if (!first_emitted_sequence) first_emitted_sequence = fresh_first;
        last_emitted_sequence =
            has_last ? std::max(last_emitted, fresh_last)
                     : std::optional<uint64_t>(fresh_last);
        last_emitted_init = running_emitted_init;
        active_init = seg_index ? running_active : active_init;
        last_snapshot_first_sequence = fresh_first;
        emitted_segments_ = std::move(new_emitted);
        if (fresh.live.has_target_duration) {
            target_duration = fresh.live.target_duration;
            has_target_duration = true;
        }
        playlist_url = fresh.live.playlist_url.empty() ? fresh.source_url
                                                       : fresh.live.playlist_url;
        reload_url = complete ? std::string()
                               : (!fresh.live.reload_url.empty()
                                      ? fresh.live.reload_url
                                      : playlist_url);

        out.complete = complete;
        out.end_list = end_list;
        out.live_snapshot = eff_live && !complete;
        out.duplicate_snapshot = out.segments.empty();
        out.snapshot_count = snapshot_count;
        out.last_emitted_sequence = last_emitted_sequence;
        out.poll_delay_seconds = next_poll_delay_seconds();
        out.reload_url = reload_url;
        return out;
    }

private:
    // Identities of emitted segments still inside the sliding window
    // (sequences >= last snapshot's first). Pruned on each ingest; the
    // regress check on first_sequence guarantees overlaps stay verifiable.
    std::map<uint64_t, detail::LiveSegmentIdentity> emitted_segments_;
};
// Free-function form of LiveSession::ingest (AssemblyPlan and ManifestPlan).
inline LiveIngest ingest_live_snapshot(LiveSession& session,
                                       const AssemblyPlan& fresh) {
    return session.ingest(fresh);
}
inline LiveIngest ingest_live_snapshot(LiveSession& session,
                                       const ManifestPlan& fresh) {
    return session.ingest(fresh);
}

// ---------------------------------------------------------------------------
// DashLiveSession: the DASH analogue of LiveSession (pure planner, no IO).
// Python core/media.py parse_mpd() is snapshot-only (no type=dynamic,
// minimumUpdatePeriod, or reload handling), so there is no Python live
// counterpart to mirror; this planner is new, on the native side only.
//
// Dedupe identity: Segment carries no timeline ($Time$) field -- only
// media URL/range, sequence, key, and init -- so the dedupe key is exactly
// media URL + byte range + key identity + init identity (serialized by
// detail::dash_segment_key). For SegmentTemplate snapshots `sequence`
// (startNumber-based, assigned by the parser) is contiguous and is used
// additionally to prove a non-overlapping (fully slid window) append and
// to reject gaps/regressions; for SegmentList snapshots every sequence is
// 0, so continuity can only be proven by an overlapping suffix -- a
// no-overlap SegmentList snapshot is rejected as an unverifiable gap
// (fail closed) rather than silently appended.
//
// Fail-closed (media_parity::Error), session untouched on throw: ingest
// after completion, non-DASH plans, invalid/DRM/encrypted-DASH segments
// (via validate_manifest_plan), a Representation/bandwidth change from
// the first snapshot, fetches inconsistent with segments, duplicate
// segment identities within one snapshot, overlapping segments that are
// not the exact emitted suffix (inconsistent overlap / regression), a
// sequence gap, an unverifiable no-overlap append (SegmentList), and any
// snapshot that is neither dynamic-live nor marked complete. Completion
// happens only on a static snapshot (type absent/"static", i.e.
// DashLiveDescriptor::complete), emitting its new tail first.
inline constexpr uint64_t dash_live_poll_delay_min_seconds = 1;
inline constexpr uint64_t dash_live_poll_delay_max_seconds = 300;
inline constexpr uint64_t dash_live_poll_delay_default_seconds = 2;

// Poll delay: ceil(minimumUpdatePeriod) clamped to [1, 300]s (ceil so a
// fractional period like PT2.5S never polls faster than advertised).
// Absent/zero update period falls back to the default; complete = 0.
inline uint64_t dash_live_poll_delay_seconds(bool has_update_period,
                                             double update_period_seconds,
                                             bool complete = false) {
    if (complete) return 0;
    if (!has_update_period || !(update_period_seconds > 0))
        return dash_live_poll_delay_default_seconds;
    double delay = std::ceil(update_period_seconds);
    if (!(delay >= 1)) delay = 1;
    if (delay > static_cast<double>(dash_live_poll_delay_max_seconds))
        delay = static_cast<double>(dash_live_poll_delay_max_seconds);
    return static_cast<uint64_t>(delay);
}

namespace detail {
inline std::string dash_iv_hex(const std::array<uint8_t, 16>& iv) {
    static constexpr char digits[] = "0123456789abcdef";
    std::string out;
    out.reserve(32);
    for (uint8_t b : iv) { out += digits[b >> 4]; out += digits[b & 15]; }
    return out;
}
// Serialized segment identity (see DashLiveSession notes). \x1f cannot
// appear in a validated URL (control bytes are rejected), and IV bytes
// are hex-encoded, so the join is unambiguous.
inline std::string dash_segment_key(const Segment& segment) {
    const LiveSegmentIdentity id = live_segment_identity(segment);
    const char sep = '\x1f';
    std::string key = id.media_url;
    key += sep; key += id.media_range.present ? '1' : '0';
    key += sep; key += std::to_string(id.media_range.offset);
    key += sep; key += std::to_string(id.media_range.length);
    key += sep; key += id.key_uri;
    key += sep; key += dash_iv_hex(id.key_iv);
    key += sep; key += id.key_explicit_iv ? '1' : '0';
    key += sep; key += id.init.present ? '1' : '0';
    key += sep; key += id.init.url;
    key += sep; key += id.init.range.present ? '1' : '0';
    key += sep; key += std::to_string(id.init.range.offset);
    key += sep; key += std::to_string(id.init.range.length);
    key += sep; key += id.init.key_uri;
    key += sep; key += dash_iv_hex(id.init.key_iv);
    key += sep; key += id.init.key_explicit_iv ? '1' : '0';
    return key;
}
} // namespace detail

struct DashLiveIngest {
    std::vector<AssemblyItem> fetches;
    std::vector<Segment> segments; // the new media segments emitted
    bool complete = false; // completed by this (static) snapshot
    bool live_snapshot = false; // this snapshot was still dynamic/live
    bool duplicate_snapshot = false; // no new segments (exact re-poll)
    uint64_t snapshot_count = 0;
    uint64_t emitted_count = 0; // total segments emitted by the session
    uint64_t poll_delay_seconds = 0; // 0 iff complete: do not poll again
    std::string reload_url; // final MPD URL to poll next; empty iff complete
    std::string representation_id;
    double update_period_seconds = 0;
    bool has_update_period = false;
    bool has_new_segments() const { return !segments.empty(); }
};

struct DashLiveSession {
    bool started = false;
    bool complete = false;
    uint64_t snapshot_count = 0;
    uint64_t emitted_count = 0;
    std::string playlist_url; // final MPD URL of the latest snapshot
    std::string reload_url; // empty iff complete (or not started)
    std::string representation_id; // pinned by the first snapshot
    uint64_t bandwidth = 0;
    double update_period_seconds = 0; // last advertised, if any
    bool has_update_period = false;
    std::optional<LiveInitIdentity> last_emitted_init;
    std::optional<LiveInitIdentity> active_init;
    // Contiguous-template-sequence tracking (nullopt for SegmentList).
    std::optional<uint64_t> first_emitted_sequence;
    std::optional<uint64_t> last_emitted_sequence;
    std::optional<uint64_t> last_snapshot_first_sequence;

    bool is_complete() const { return complete; }
    uint64_t next_poll_delay_seconds() const {
        return dash_live_poll_delay_seconds(has_update_period,
                                            update_period_seconds, complete);
    }

    DashLiveIngest ingest(const ManifestPlan& fresh) {
        return ingest(to_assembly_plan(fresh));
    }

    DashLiveIngest ingest(const AssemblyPlan& fresh) {
        if (complete)
            throw Error("DASH live session already complete: reload of a completed session");
        if (fresh.kind != "dash")
            throw Error("DASH live session only supports DASH snapshots");
        {
            ManifestPlan check;
            check.kind = fresh.kind;
            check.source_url = fresh.source_url;
            check.live_snapshot = fresh.live_snapshot;
            check.segments = fresh.segments;
            check.end_list = fresh.end_list;
            check.complete = fresh.complete;
            check.live = fresh.live;
            check.dash_live = fresh.dash_live;
            check.representation_id = fresh.representation_id;
            check.bandwidth = fresh.bandwidth;
            validate_manifest_plan(check);
        }
        const DashLiveDescriptor& d = fresh.dash_live;
        if (!d.representation_id.empty() && !fresh.representation_id.empty() &&
            d.representation_id != fresh.representation_id)
            throw Error("DASH live descriptor inconsistent with plan representation");
        if (started) {
            if (fresh.representation_id != representation_id)
                throw Error("DASH live representation changed between snapshots");
            if (fresh.bandwidth && bandwidth &&
                fresh.bandwidth != bandwidth)
                throw Error("DASH live representation bandwidth changed between snapshots");
        }
        const bool is_dynamic = d.dynamic_mpd || d.live_snapshot ||
                                d.mpd_type == "dynamic" || fresh.live_snapshot ||
                                fresh.live.live_snapshot;
        const bool marked_complete =
            d.complete || fresh.complete || fresh.end_list || fresh.live.end_list;
        if (d.mpd_type == "static" && is_dynamic)
            throw Error("DASH live descriptor inconsistent: static MPD marked live");
        if (is_dynamic && marked_complete)
            throw Error("dynamic DASH snapshot marked complete");
        if (!is_dynamic && !marked_complete)
            throw Error("DASH snapshot neither live nor complete");
        const bool eff_complete = !is_dynamic && marked_complete;

        const std::vector<Segment>& segs = fresh.segments; // non-empty: validated
        // Duplicate identities within one snapshot would make the dedupe
        // key ambiguous (e.g. a template with no $Number$/$Time$): reject.
        std::vector<std::string> keys;
        keys.reserve(segs.size());
        {
            std::map<std::string, size_t> seen;
            for (const Segment& seg : segs) {
                std::string key = detail::dash_segment_key(seg);
                if (!seen.emplace(key, keys.size()).second)
                    throw Error("duplicate segment identity within DASH snapshot");
                keys.push_back(std::move(key));
            }
        }
        bool seq_mode = true;
        for (size_t i = 1; i < segs.size(); ++i) {
            if (segs[i - 1].sequence == std::numeric_limits<uint64_t>::max() ||
                segs[i].sequence != segs[i - 1].sequence + 1) {
                seq_mode = false;
                break;
            }
        }
        const uint64_t fresh_first = segs.front().sequence;
        const uint64_t fresh_last = segs.back().sequence;

        std::vector<AssemblyItem> derived;
        for (const FetchItem& item : assembly_order(segs))
            derived.push_back(to_assembly_item(item));
        if (!fresh.fetches.empty()) {
            bool same = fresh.fetches.size() == derived.size();
            for (size_t i = 0; same && i < derived.size(); ++i) {
                const AssemblyItem& a = fresh.fetches[i];
                const AssemblyItem& b = derived[i];
                same = a.initialization == b.initialization &&
                       a.sequence == b.sequence && a.iv == b.iv &&
                       a.resource.url == b.resource.url &&
                       a.resource.range.present == b.resource.range.present &&
                       a.resource.range.offset == b.resource.range.offset &&
                       a.resource.range.length == b.resource.range.length &&
                       a.key.uri == b.key.uri && a.key.iv == b.key.iv &&
                       a.key.explicit_iv == b.key.explicit_iv;
            }
            if (!same)
                throw Error("DASH live assembly fetches inconsistent with segments");
        }

        if (started && seq_mode && last_snapshot_first_sequence &&
            fresh_first < *last_snapshot_first_sequence)
            throw Error("DASH live snapshot regressed: first sequence went backwards");
        if (started && seq_mode && last_emitted_sequence &&
            fresh_last < *last_emitted_sequence)
            throw Error("DASH live snapshot regressed: last sequence went backwards");

        // Overlap must be a prefix of this snapshot and the exact suffix
        // of everything emitted so far, in order.
        size_t first_new = segs.size();
        for (size_t i = 0; i < segs.size(); ++i) {
            if (!emitted_index_.count(keys[i])) { first_new = i; break; }
        }
        for (size_t i = 0; i < first_new; ++i) {
            uint64_t expected = static_cast<uint64_t>(emitted_keys_.size()) -
                                static_cast<uint64_t>(first_new) +
                                static_cast<uint64_t>(i);
            if (emitted_index_.at(keys[i]) != expected)
                throw Error("DASH live overlapping segment is inconsistent with emitted segments");
        }
        for (size_t i = first_new; i < segs.size(); ++i)
            if (emitted_index_.count(keys[i]))
                throw Error("DASH live overlapping segment is inconsistent with emitted segments");
        if (started && first_new == 0) {
            if (seq_mode && last_emitted_sequence) {
                if (*last_emitted_sequence ==
                        std::numeric_limits<uint64_t>::max() ||
                    fresh_first > *last_emitted_sequence + 1)
                    throw Error("DASH live gap: media sequence jumped");
                if (fresh_first <= *last_emitted_sequence)
                    throw Error("DASH live overlapping segment is inconsistent with emitted segments");
            } else {
                throw Error("DASH live gap cannot be verified without overlapping segments or contiguous sequences");
            }
        }
        auto is_new = [&](size_t i) { return i >= first_new; };

        // Sweep derived fetches: emit an init only for a new segment whose
        // init differs from the init active just before it (unchanged
        // inits suppressed across reloads, changed inits re-emitted).
        DashLiveIngest out;
        std::optional<LiveInitIdentity> running_active =
            started ? active_init : std::nullopt;
        std::optional<LiveInitIdentity> running_emitted_init = last_emitted_init;
        size_t seg_index = 0;
        for (const AssemblyItem& item : derived) {
            if (seg_index >= segs.size() ||
                segs[seg_index].sequence != item.sequence)
                throw Error("DASH live assembly fetches inconsistent with segments");
            const Segment& seg = segs[seg_index];
            LiveInitIdentity seg_init = detail::live_init_identity(seg);
            if (item.initialization) {
                if (is_new(seg_index) &&
                    !(running_active && *running_active == seg_init)) {
                    out.fetches.push_back(item);
                    running_emitted_init = seg_init;
                }
            } else {
                if (is_new(seg_index)) {
                    out.fetches.push_back(item);
                    out.segments.push_back(seg);
                }
                running_active =
                    seg.init ? std::optional<LiveInitIdentity>(seg_init)
                             : std::nullopt;
                ++seg_index;
            }
        }
        if (seg_index != segs.size())
            throw Error("DASH live assembly fetches inconsistent with segments");

        // Commit (all validation above is side-effect free). Emitted keys
        // are retained for the session's lifetime -- pruning them would
        // let a replayed old segment look new -- at the cost of memory
        // growing with the recording length.
        for (size_t i = first_new; i < keys.size(); ++i) {
            emitted_index_[keys[i]] = static_cast<uint64_t>(emitted_keys_.size());
            emitted_keys_.push_back(keys[i]);
        }
        started = true;
        complete = eff_complete;
        ++snapshot_count;
        emitted_count = static_cast<uint64_t>(emitted_keys_.size());
        if (representation_id.empty()) representation_id = fresh.representation_id;
        if (!bandwidth) bandwidth = fresh.bandwidth;
        if (d.has_update_period) {
            update_period_seconds = d.update_period_seconds;
            has_update_period = true;
        }
        last_emitted_init = running_emitted_init;
        active_init = seg_index ? running_active : active_init;
        if (seq_mode) {
            if (!first_emitted_sequence)
                first_emitted_sequence = fresh_first;
            last_emitted_sequence = fresh_last;
            last_snapshot_first_sequence = fresh_first;
        } else {
            last_emitted_sequence.reset();
            last_snapshot_first_sequence.reset();
        }
        playlist_url = !d.source_url.empty()
                           ? d.source_url
                           : (!fresh.live.playlist_url.empty()
                                  ? fresh.live.playlist_url
                                  : fresh.source_url);
        reload_url = complete ? std::string()
                              : (!d.reload_url.empty()
                                     ? d.reload_url
                                     : (!fresh.live.reload_url.empty()
                                            ? fresh.live.reload_url
                                            : fresh.source_url));

        out.complete = complete;
        out.live_snapshot = is_dynamic && !complete;
        out.duplicate_snapshot = out.segments.empty();
        out.snapshot_count = snapshot_count;
        out.emitted_count = emitted_count;
        out.poll_delay_seconds = next_poll_delay_seconds();
        out.reload_url = reload_url;
        out.representation_id = representation_id;
        out.update_period_seconds = update_period_seconds;
        out.has_update_period = has_update_period;
        return out;
    }

private:
    std::vector<std::string> emitted_keys_; // emission order
    std::map<std::string, uint64_t> emitted_index_; // key -> emission index
};
inline DashLiveIngest ingest_dash_live_snapshot(DashLiveSession& session,
                                                const AssemblyPlan& fresh) {
    return session.ingest(fresh);
}
inline DashLiveIngest ingest_dash_live_snapshot(DashLiveSession& session,
                                                const ManifestPlan& fresh) {
    return session.ingest(fresh);
}

} // namespace media_parity
