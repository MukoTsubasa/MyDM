"""Compile+run tests for native/sounds_checksum.h.

Compiles a zig c++ harness (-Wall -Wextra -Werror, -lwinmm -lbcrypt)
that takes exact function pointers (ui_dialogs test style) and exercises:
settings-JSON parsing (missing/empty/wrong types), event selection
mirroring app/main.py:2693-2700, SHA-256 known vectors (empty, "abc",
1 MiB pattern whose expected digest Python computes), verify
match/mismatch/normalisation, error cases, completion-hook dispatch,
and a guarded runtime play of a minimal temp WAV (must return, never
hang; audio-device presence is not asserted). Mirrors core/sounds.py
and the downloader.py:1160-1168 / app/main.py:716-762 checksum flow.
"""

import hashlib
import pathlib
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "sounds_checksum.h"
#include <cassert>
#include <iostream>
#include <string>
#include <type_traits>

using namespace sounds_checksum;

// Exact API signatures (function pointers; mirrors test_native_ui_dialogs).
using PlayWideFn = bool (*)(const std::wstring&);
using PlayFn = bool (*)(const SoundSettings&, SoundEvent);
using ComputeWideFn = Sha256Result (*)(const std::wstring&, const bool*);
using ComputeNarrowFn = Sha256Result (*)(std::string_view, const bool*);
using VerifyWideFn = VerifyOutcome (*)(const std::wstring&, std::string_view,
                                       const bool*);
using ParseSoundsFn = SoundsParseResult (*)(std::string_view);
using EventNarrowFn = SoundEvent (*)(std::optional<std::string_view>,
                                     std::string_view);
using EventWideFn = SoundEvent (*)(std::optional<std::wstring_view>,
                                   std::wstring_view);
using HookFn = CompletionEventHooks::Hook;
static_assert(std::is_same_v<PlayWideFn, PlayWideFn>);
PlayWideFn const play_wide_fn = static_cast<PlayWideFn>(&play_sound_file_wide);
PlayFn const play_fn = static_cast<PlayFn>(&play_sound);
ComputeWideFn const compute_wide_fn =
    static_cast<ComputeWideFn>(static_cast<Sha256Result (*)(const std::wstring&, const bool*)>(&compute_file_sha256));
ComputeNarrowFn const compute_narrow_fn =
    static_cast<ComputeNarrowFn>(static_cast<Sha256Result (*)(std::string_view, const bool*)>(&compute_file_sha256));
VerifyWideFn const verify_fn = static_cast<VerifyWideFn>(&verify_file_sha256);
ParseSoundsFn const parse_sounds_fn =
    static_cast<ParseSoundsFn>(&parse_sounds_value_json);
EventNarrowFn const event_narrow_fn =
    static_cast<EventNarrowFn>(&event_for_transition);
EventWideFn const event_wide_fn = static_cast<EventWideFn>(&event_for_transition);
HookFn const completed_hook_fn = static_cast<HookFn>(&default_on_completed);
std::string g_workdir;   // argv[2], wide-converted at need
std::string g_pattern_hex;  // argv[3]

std::wstring wpath(const std::string& name) {
    return utf8_to_wide(g_workdir + "\\" + name);
}
void write_file(const std::string& name, const std::string& bytes) {
    FILE* f = fopen((g_workdir + "\\" + name).c_str(), "wb");
    assert(f);
    fwrite(bytes.data(), 1, bytes.size(), f);
    fclose(f);
}
const char* kEmptyHex =
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
const char* kAbcHex =
    "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";

void settings_parse() {
    // Absent/empty/null behave like config.get("sounds") or {} (sounds.py:11).
    for (const char* text : {"", "  ", "null"}) {
        auto r = parse_sounds_fn(text);
        assert(r.ok && !r.present);
        assert(r.settings.completed.empty() && r.settings.error.empty());
    }
    auto empty_obj = parse_sounds_fn("{}");
    assert(empty_obj.ok && empty_obj.present);
    assert(empty_obj.settings.completed.empty());
    // Trimmed on load (dialogs.py:390-391 strips on save).
    auto r = parse_sounds_fn(
        "{\"completed\":\"  C:\\\\snd\\\\done.wav  \",\"error\":\"err.wav\","
        "\"unknown\":\"x\"}");
    assert(r.ok && r.present);
    assert(r.settings.completed == "C:\\snd\\done.wav");
    assert(r.settings.error == "err.wav");
    // Wrong-typed fields drop to empty (migration policy), object still ok.
    auto bad_types = parse_sounds_fn("{\"completed\":123,\"error\":true}");
    assert(bad_types.ok && bad_types.present);
    assert(bad_types.settings.completed.empty());
    assert(bad_types.settings.error.empty());
    // Non-object / malformed JSON: not ok, stays disabled.
    for (const char* text : {"[1,2]", "\"done.wav\"", "42", "{oops"}) {
        auto bad = parse_sounds_fn(text);
        assert(!bad.ok);
        assert(bad.settings.completed.empty() && bad.settings.error.empty());
    }
    // Whole-config shape (config["sounds"], dialogs.py:252).
    auto cfg = sounds_from_config_json(
        "{\"download_dir\":\"C:\\\\DL\",\"sounds\":{\"completed\":\"a.wav\"}}");
    assert(cfg.ok && cfg.present && cfg.settings.completed == "a.wav");
    assert(cfg.settings.error.empty());
    auto cfg_none = sounds_from_config_json("{\"download_dir\":\"C:\\\\DL\"}");
    assert(cfg_none.ok && !cfg_none.present);
    auto cfg_null = sounds_from_config_json("{\"sounds\":null}");
    assert(cfg_null.ok && !cfg_null.present);
    auto cfg_bad = sounds_from_config_json("{\"sounds\":\"a.wav\"}");
    assert(!cfg_bad.ok && cfg_bad.present);
    assert(!sounds_from_config_json("not json").ok);
    // Round-trip through the Python bare-object writer shape.
    SoundSettings want{"C:\\snd\\done.wav", "C:\\snd\\err.wav"};
    auto rt = parse_sounds_fn(sounds_to_json(want));
    assert(rt.ok && rt.settings.completed == want.completed);
    assert(rt.settings.error == want.error);
    // Wave-1 split keys (main.cpp sound_completed/sound_error).
    auto pair = sound_settings_from_pair("  a.wav ", " b.wav");
    assert(pair.completed == "a.wav" && pair.error == "b.wav");
    assert(std::string(kKeySoundCompleted) == "sound_completed");
    assert(std::string(kKeySoundError) == "sound_error");
    assert(std::string(kKeySoundsJson) == "sounds");
}

void event_selection() {
    using SE = SoundEvent;
    // First sighting (previous unknown) never fires: main.py:2696 guard.
    assert(event_narrow_fn(std::nullopt, "completed") == SE::none);
    assert(event_narrow_fn(std::string_view("downloading"), "completed") == SE::completed);
    assert(event_narrow_fn(std::string_view("downloading"), "error") == SE::error);
    assert(event_narrow_fn(std::string_view("completed"), "completed") == SE::none);
    assert(event_narrow_fn(std::string_view("paused"), "downloading") == SE::none);
    assert(event_narrow_fn(std::string_view("error"), "completed") == SE::completed);
    assert(event_wide_fn(std::wstring_view(L"queued"), L"error") == SE::error);
    assert(event_wide_fn(std::nullopt, L"completed") == SE::none);
    assert(std::string(sound_event_name(SE::completed)) == "completed");
    assert(std::string(sound_event_name(SE::error)) == "error");
    assert(sound_event_name(SE::none)[0] == '\0');
    // Enablement derivation: non-empty path only (sounds.py:13).
    SoundSettings both{"done.wav", "err.wav"};
    SoundSettings blank{"", "  "};
    assert(sound_enabled_for(both, SE::completed));
    assert(sound_enabled_for(both, SE::error));
    assert(!sound_enabled_for(blank, SE::completed));
    assert(!sound_enabled_for(both, SE::none));
    assert(any_sound_enabled(both) && !any_sound_enabled(blank));
    assert(sound_path_for_event(both, SE::error) == "err.wav");
    assert(sound_path_for_event(both, SE::none).empty());
    assert(is_wav_path("C:\\x\\DONE.WAV") && !is_wav_path("C:\\x\\done.mp3"));
    assert(is_wav_path(" .wav") == false);  // no basename before suffix
}

void sha256_vectors() {
    write_file("empty.bin", "");
    write_file("abc.bin", "abc");
    auto empty = compute_wide_fn(wpath("empty.bin"), nullptr);
    assert(empty.ok && empty.error == FileChecksumError::ok);
    assert(empty.hex == kEmptyHex && empty.bytes == 0);
    auto abc = compute_narrow_fn(g_workdir + "\\abc.bin", nullptr);
    assert(abc.ok && abc.hex == kAbcHex && abc.bytes == 3);
    // Convenience out-param form.
    std::string hex; FileChecksumError err;
    assert(compute_file_sha256_hex(wpath("abc.bin"), hex, err));
    assert(hex == kAbcHex && err == FileChecksumError::ok);
    assert(format_sha256_result(hex) == std::string("sha256:") + kAbcHex);
}

void sha256_1mib() {
    std::string data;
    data.resize(1024 * 1024);
    for (size_t i = 0; i < data.size(); ++i)
        data[i] = char((i * 31 + (i >> 8)) % 251);
    write_file("pattern.bin", data);
    auto r = compute_file_sha256(wpath("pattern.bin"));
    assert(r.ok && r.bytes == 1024 * 1024);
    assert(r.hex == g_pattern_hex);  // expected digest computed by Python
}

void verify_cases() {
    write_file("abc.bin", "abc");
    std::wstring p = wpath("abc.bin");
    auto bare = verify_fn(p, kAbcHex, nullptr);
    assert(bare.result == VerifyResult::match && bare.computed_hex == kAbcHex);
    // Case-insensitive, separator/whitespace tolerant, algorithm-prefixed.
    assert(verify_fn(p, "BA7816BF8F01CFEA414140DE5DAE2223B00361A396177A9CB410FF61F20015AD", nullptr).result == VerifyResult::match);
    assert(verify_fn(p, "ba78 16bf 8f01 cfea 4141 40de 5dae 2223 b003 61a3 9617 7a9c b410 ff61 f200 15ad", nullptr).result == VerifyResult::match);
    assert(verify_fn(p, "ba:78:16:bf:8f:01:cf:ea:41:41:40:de:5d:ae:22:23:b0:03:61:a3:96:17:7a:9c:b4:10:ff:61:f2:00:15:ad", nullptr).result == VerifyResult::match);
    std::string prefixed = std::string("SHA256:") + to_upper_hex(kAbcHex);
    assert(verify_fn(p, prefixed, nullptr).result == VerifyResult::match);
    // Stored Python result string (downloader.py:1166) verifies too.
    std::string stored = format_sha256_result(kAbcHex);
    assert(verify_checksum_result_file(p, stored).result == VerifyResult::match);
    // Mismatch and invalid expected are distinct outcomes.
    std::string flipped = kAbcHex; flipped.back() = flipped.back() == '0' ? '1' : '0';
    auto miss = verify_fn(p, flipped, nullptr);
    assert(miss.result == VerifyResult::mismatch && miss.error == FileChecksumError::ok);
    assert(verify_fn(p, "abc", nullptr).result == VerifyResult::error);
    assert(verify_fn(p, "abc", nullptr).error == FileChecksumError::invalid_expected);
    assert(verify_fn(p, "", nullptr).error == FileChecksumError::invalid_expected);
    // Non-SHA-256 stored algorithms cannot be recomputed by this header.
    std::string md5ish = std::string("md5:") + std::string(32, 'a');
    assert(verify_checksum_result_file(p, md5ish).error == FileChecksumError::invalid_expected);
    // Text helpers.
    std::string algo, hex;
    assert(parse_checksum_result(stored, algo, hex));
    assert(algo == "sha256" && hex == kAbcHex);
    assert(format_checksum_result("SHA256", to_upper_hex(kAbcHex)) == stored);
    assert(checksum_verified_text(stored) == "Verified: " + stored);
    assert(to_upper_hex(kAbcHex).find('b') == std::string::npos);
    assert(format_grouped_hex("ba7816bf8f01") == "ba78 16bf 8f01");
    assert(format_grouped_hex("ba7816bf", 2, ':') == "ba:78:16:bf");
    assert(normalize_hex_digest(" BA:78 ") == "ba78");
    assert(constant_time_equal("abc", "abc") && !constant_time_equal("abc", "abd"));
    assert(!constant_time_equal("abc", "abcd"));
    assert(std::string(verify_result_name(VerifyResult::mismatch)) == "mismatch");
}

void checksum_errors() {
    auto missing = compute_file_sha256(wpath("nope.bin"));
    assert(!missing.ok && missing.error == FileChecksumError::not_found);
    assert(std::string(file_checksum_error_name(missing.error)) == "not_found");
    auto empty_path = compute_file_sha256(std::wstring());
    assert(empty_path.error == FileChecksumError::empty_path);
    auto empty_narrow = compute_file_sha256(std::string_view("  "));
    assert(empty_narrow.error == FileChecksumError::empty_path);
    // Verify surfaces the same file errors, not a mismatch.
    auto v = verify_file_sha256(wpath("nope.bin"), kAbcHex);
    assert(v.result == VerifyResult::error && v.error == FileChecksumError::not_found);
    // Directory cannot be hashed as a file.
    auto dir = compute_file_sha256(utf8_to_wide(g_workdir));
    assert(!dir.ok && dir.error == FileChecksumError::unreadable);
    // Cancellation is distinct and honoured before any hashing.
    bool cancelled = true;
    auto c = compute_file_sha256(wpath("abc.bin"), &cancelled);
    assert(!c.ok && c.error == FileChecksumError::cancelled && c.hex.empty());
    auto cv = verify_file_sha256(wpath("abc.bin"), kAbcHex, &cancelled);
    assert(cv.result == VerifyResult::error && cv.error == FileChecksumError::cancelled);
    std::string hex; FileChecksumError err;
    assert(!compute_file_sha256_hex(wpath("nope.bin"), hex, err));
    assert(hex.empty() && err == FileChecksumError::not_found);
}

int g_completed_calls = 0, g_error_calls = 0;
std::wstring g_last_path;
bool on_completed_rec(const std::wstring& p, const SoundSettings& s, void* u) {
    ++g_completed_calls; g_last_path = p;
    assert(u && *static_cast<int*>(u) == 7);
    return play_completed_sound(s);
}
bool on_error_rec(const std::wstring& p, const SoundSettings& s, void* u) {
    ++g_error_calls; g_last_path = p; (void)u;
    return play_error_sound(s);
}

void hooks_dispatch() {
    int token = 7;
    CompletionEventHooks hooks;
    hooks.on_completed = static_cast<HookFn>(&on_completed_rec);
    hooks.on_error = static_cast<HookFn>(&on_error_rec);
    hooks.user = &token;
    SoundSettings sounds{"done.wav", "err.wav"};
    std::wstring p = wpath("abc.bin");
    // No event -> no hook. completed transition -> on_completed once
    // (return value false: done.wav does not exist here, still no crash).
    assert(!dispatch_completion_event(hooks, SoundEvent::none, p, sounds));
    assert(g_completed_calls == 0 && g_error_calls == 0);
    SoundEvent ev = handle_status_transition(
        hooks, std::optional<std::wstring_view>(L"downloading"),
        L"completed", p, sounds);
    assert(ev == SoundEvent::completed);
    assert(g_completed_calls == 1 && g_error_calls == 0 && g_last_path == p);
    ev = handle_status_transition(hooks, std::optional<std::string_view>("downloading"),
                                  "error", p, sounds);
    assert(ev == SoundEvent::error && g_error_calls == 1);
    // First sighting dispatches nothing.
    ev = handle_status_transition(hooks, std::optional<std::wstring_view>(),
                                  L"completed", p, sounds);
    assert(ev == SoundEvent::none && g_completed_calls == 1);
    // Null hooks fall back to the default play behaviour (false: no file).
    CompletionEventHooks bare;
    assert(!dispatch_completion_event(bare, SoundEvent::completed, p, sounds));
    auto defaults = make_default_hooks();
    assert(defaults.on_completed == completed_hook_fn);
    assert(!dispatch_completion_event(defaults, SoundEvent::error, p, sounds));
}

void play_runtime() {
    // Missing/empty paths are silent no-ops (core/sounds.py:13-14):
    // these must deterministically return false and never block.
    assert(!play_wide_fn(wpath("missing.wav")));
    assert(!play_wide_fn(std::wstring()));
    assert(!play_fn(SoundSettings{"", ""}, SoundEvent::completed));
    assert(play_fn(SoundSettings{"", ""}, SoundEvent::error) == false);
    // A real, minimal valid WAV: PlaySoundW is async (SND_ASYNC), so this
    // returns promptly; the bool depends on the host audio device, so
    // only completion (no crash/hang) is asserted here.
    std::string wav;
    auto put32 = [&](unsigned v) {
        for (int i = 0; i < 4; ++i) wav.push_back(char((v >> (8 * i)) & 0xff));
    };
    auto put16 = [&](unsigned v) {
        wav.push_back(char(v & 0xff)); wav.push_back(char((v >> 8) & 0xff));
    };
    std::string samples(800, '\0');  // 400 silent 16-bit frames
    wav += "RIFF"; put32(unsigned(36 + samples.size())); wav += "WAVE";
    wav += "fmt "; put32(16); put16(1); put16(1); put32(8000); put32(16000);
    put16(2); put16(16);
    wav += "data"; put32(unsigned(samples.size())); wav += samples;
    write_file("tick.wav", wav);
    (void)play_wide_fn(wpath("tick.wav"));
    SoundSettings s{wide_to_utf8(wpath("tick.wav")), "missing.wav"};
    (void)play_completed_sound(s);   // async; result is device-dependent
    assert(!play_error_sound(s));    // missing file: deterministic false
}

int main(int argc, char** argv) {
    assert(play_wide_fn && play_fn && compute_wide_fn && compute_narrow_fn &&
           verify_fn && parse_sounds_fn && event_narrow_fn && event_wide_fn);
    if (argc != 4) return 2;
    g_workdir = argv[2];
    g_pattern_hex = argv[3];
    std::string name(argv[1]);
    if (name == "settings_parse") settings_parse();
    else if (name == "event_selection") event_selection();
    else if (name == "sha256_vectors") sha256_vectors();
    else if (name == "sha256_1mib") sha256_1mib();
    else if (name == "verify_cases") verify_cases();
    else if (name == "checksum_errors") checksum_errors();
    else if (name == "hooks_dispatch") hooks_dispatch();
    else if (name == "play_runtime") play_runtime();
    else return 2;
    std::cout << "ok\n";
}
"""


def _pattern_bytes() -> bytes:
    return bytes(((i * 31 + (i >> 8)) % 251) for i in range(1024 * 1024))


class NativeSoundsChecksumTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-sounds-checksum-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.workdir = pathlib.Path(cls.temp.name) / "files"
        cls.workdir.mkdir()
        source = pathlib.Path(cls.temp.name) / "sounds_checksum.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "sounds_checksum.exe"
        source.write_text(HARNESS, encoding="utf-8")
        # zig links winmm for PlaySoundW; bcrypt already used by updater.
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe), "-lwinmm", "-lbcrypt"],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        cls.pattern_hex = hashlib.sha256(_pattern_bytes()).hexdigest()

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario, str(self.workdir), self.pattern_hex],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_settings_json_parse(self):
        self.check("settings_parse")

    def test_event_selection(self):
        self.check("event_selection")

    def test_sha256_known_vectors(self):
        self.check("sha256_vectors")

    def test_sha256_1mib_pattern(self):
        self.check("sha256_1mib")

    def test_verify_match_mismatch_normalization(self):
        self.check("verify_cases")

    def test_checksum_error_cases(self):
        self.check("checksum_errors")

    def test_completion_hooks_dispatch(self):
        self.check("hooks_dispatch")

    def test_play_runtime_valid_wav_never_hangs(self):
        self.check("play_runtime")

    def test_header_structure_and_link_requirements(self):
        text = (ROOT / "native" / "sounds_checksum.h").read_text(encoding="utf-8")
        low = text.lower()
        # Real WinMM/BCrypt paths with the documented libraries.
        for needle in ("playsoundw", "snd_filename", "snd_async",
                       "snd_nodefault", "bcrypt_sha256_algorithm",
                       "bcryptopenalgorithmprovider", "-lwinmm", "-lbcrypt",
                       "mydm_sounds_checksum_no_winmm"):
            self.assertIn(needle, low)
        # Python behaviour anchors: fallback-free, fail-silent, display text.
        self.assertIn("Verified: ", text)
        self.assertIn('return "Verified: " +', text)
        for label in ("sound_completed", "sound_error", "sounds"):
            self.assertIn(label, text)
        # Header-only: no storage, no dialogs, no database.
        for banned in ("sqlite3", "messageboxw(", "createthread"):
            self.assertNotIn(banned, low)


if __name__ == "__main__":
    unittest.main()
