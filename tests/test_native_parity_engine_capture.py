"""Bounded native-engine parity checks: capture, queue and settings.

Static source checks against ``native/main.cpp`` with the Python reference
under ``old-python-build/`` as the behavioural anchor.  These pin the
high/critical invariants that are easy to regress while UI wiring changes
line numbers around them; they are not a runtime/Win32 parity sign-off.

Scope note: the checks below only cover the engine regions owned by the
engine worker (Store, capture/native_host, queue scheduling, settings
persistence).  Dialog painting and menu layout are covered by the
``test_native_ui_*`` suites instead.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sqlite3
import struct
import subprocess
import tempfile
import unittest
from contextlib import closing

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"
EXE = pathlib.Path(os.environ.get("MYDM_NATIVE_TEST_EXE",
                                 "missing-native-test-exe"))


def source() -> str:
    return MAIN.read_text(encoding="utf-8", errors="replace")


def function(text: str, signature: str) -> str:
    """Return the C++ function body starting at ``signature``.

    Brace-counts while skipping comments and string/character literals so a
    JSON payload such as ``"{\\"ok\\":true}"`` cannot terminate the body.
    """
    start = text.find(signature)
    if start < 0:
        raise AssertionError(f"missing function: {signature}")
    index = text.find("{", start)
    if index < 0:
        raise AssertionError(f"missing body: {signature}")
    depth = 0
    quote = ""
    escaped = False
    line_comment = False
    block_comment = False
    while index < len(text):
        char = text[index]
        following = text[index + 1] if index + 1 < len(text) else ""
        if line_comment:
            if char == "\n":
                line_comment = False
        elif block_comment:
            if char == "*" and following == "/":
                block_comment = False
                index += 1
        elif quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
        elif char == "/" and following == "/":
            line_comment = True
            index += 1
        elif char == "/" and following == "*":
            block_comment = True
            index += 1
        elif char in "\"'":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
        index += 1
    raise AssertionError(f"unterminated function: {signature}")


def block(text: str, start_marker: str, end_marker: str) -> str:
    start = text.find(start_marker)
    if start < 0:
        raise AssertionError(f"missing block: {start_marker}")
    end = text.find(end_marker, start)
    if end < 0:
        raise AssertionError(f"missing block end: {end_marker}")
    return text[start:end]


class CaptureMetadataPersistenceTests(unittest.TestCase):
    def test_enqueue_capture_persists_reported_size_and_default_threads(self):
        body = function(source(), "std::string enqueue_capture(")
        self.assertIn("row.size = capture.file_size", body)
        # The configured default is resolved by the Store helper (clamped
        # 1..32) so no path falls back to a hardcoded/SQL default.
        self.assertIn("row.threads = store.default_threads()", body)
        # The awaiting File Info row reads its size back from the database,
        # so the capture payload's fileSize must reach the insert.
        self.assertIn("row.size", function(source(), "long long add_capture("))

    def test_add_capture_inserts_size_and_bounded_threads(self):
        body = function(source(), "long long add_capture(")
        self.assertIn("origin,size,threads", body)
        self.assertIn("?12,?13", body)
        self.assertIn("bind_int64(st, 12, row.size)", body)
        self.assertIn("bind_int64(st, 13, row.threads > 0", body)
        self.assertIn("std::clamp(row.threads, 1, 32) : default_threads()", body)

    def test_add_capture_is_durable_before_the_host_ack(self):
        body = function(source(), "long long add_capture(")
        self.assertIn("BEGIN IMMEDIATE", body)
        self.assertIn('if (!ok || !exec("COMMIT"))', body)
        host = function(source(), "std::string native_message(")
        file_info = block(host, 'if (action == "fileInfo")',
                          'if (action == "streamSizes")')
        # The awaiting placeholder is committed before the ack claims it.
        self.assertLess(file_info.find("enqueue_capture("),
                        file_info.rfind("accepted_for_display"))
        enqueue = function(source(), "std::string enqueue_capture(")
        self.assertIn('store.add_capture(row, capture.capture_id,',
                      enqueue)

    def test_enqueue_uses_prompt_helper_while_manifest_stays_silent(self):
        host = function(source(), "std::string native_message(")
        action = host[host.index('if (action != "enqueue")'):]
        manifest = block(action, "if (capture_looks_like_manifest(source))",
                         "return persist_capture_with_prompt")
        self.assertIn("enqueue_manifest_capture(store, profile, source",
                      manifest)
        self.assertIn('\\"taskId\\":', manifest)
        self.assertIn('\\"accepted_for_display\\":false', manifest)
        self.assertNotIn("prompt_required", manifest)
        self.assertIn(
            "return persist_capture_with_prompt(store, profile, source, true, prefix);",
            action)

    def test_prompt_acks_use_task_id_without_duplicating_echoed_id(self):
        text = source()
        self.assertNotIn('\\"ok\\":true,\\"id\\":', text)
        helper = function(text, "std::string persist_capture_with_prompt(")
        self.assertEqual(
            helper.count('\\"ok\\":true,\\"taskId\\":'), 3)
        host = function(text, "std::string native_message(")
        file_info = block(host, 'if (action == "fileInfo")',
                          'if (action == "streamSizes")')
        self.assertIn('return prefix + "\\"ok\\":true,\\"taskId\\":"',
                      file_info)

    def test_capture_sync_enablement_is_independent_of_file_info(self):
        host = function(source(), "std::string native_message(")
        sync = block(host, 'if (action == "sync")', 'if (action == "status"')
        self.assertIn('setting("capture_enabled")', sync)
        self.assertNotIn("show_file_info", sync)
        self.assertNotIn("load_prompt_settings", sync)

    def test_capture_sync_stays_public_only(self):
        host = function(source(), "std::string native_message(")
        sync = block(host, 'if (action == "sync")', 'if (action == "status"')
        for private in ("download_dir", "proxy_url", "proxy_bypass", "cookies",
                        "site_logins", "temp_dir", "save_path"):
            self.assertNotIn(private, sync)

    def test_probe_and_stream_sizes_are_public_only(self):
        host = function(source(), "std::string native_message(")
        probe = block(host, 'if (action == "probe")', 'if (action == "fileInfo")')
        self.assertLess(probe.find("is_public_url_native(job.url)"),
                        probe.find("probe_size("))
        self.assertIn("if (jobs.size() >= 100) break;", probe)
        self.assertIn("const Json* evidence = request.get(\"evidence\");", probe)
        self.assertIn("probe_size_authenticated(", probe)
        streams = block(host, 'if (action == "streamSizes")',
                        'if (action == "batch")')
        self.assertLess(streams.find("is_public_url_native(url)"),
                        streams.find("http_fetch_text("))
        # Variant playlists resolved from the manifest are re-checked too.
        self.assertIn("is_public_url_native(probe_url)", streams)

    def test_control_refresh_requires_a_known_job_and_valid_url(self):
        host = function(source(), "std::string native_message(")
        control = block(host, 'if (action == "control")', 'if (action == "media")')
        self.assertIn('if (!id || row.id != id) return fail("unknown job");',
                      control)
        self.assertIn('if (control == "refresh_url")', control)
        self.assertIn('if (!valid_url(url)) return fail("invalid URL");', control)
        # A refreshed URL keeps the browser origin, so LAN/proxy transports
        # stay refused without an explicit user-created job.
        self.assertIn("Store::UrlSource::browser", control)


class QueueLifecycleTests(unittest.TestCase):
    def test_every_queue_save_clamps_the_limit(self):
        body = function(source(), "bool save_queue(")
        self.assertGreaterEqual(
            len(re.findall(r"std::clamp\(max_active, 1, 16\)", body)), 3)
        insert = function(source(), "bool insert_queue_ignore(")
        self.assertIn("std::clamp(max_active, 1, 16)", insert)

    def test_queue_save_preserves_schedule_and_manual_state(self):
        body = function(source(), "bool save_queue(")
        self.assertIn("schedule_json,enabled,manual_stopped", body)
        self.assertIn("schedule_last_fired_key,schedule_auto_running", body)
        queues = function(source(), "std::vector<QueueInfo> queues()")
        for field in ("max_retries", "schedule_json", "enabled",
                      "manual_stopped", "schedule_last_fired_key",
                      "schedule_auto_running"):
            self.assertIn(field, queues)

    def test_startup_bounds_engine_limits(self):
        text = source()
        concurrent = re.search(
            r"app\.max_concurrent = limit\s*\n?\s*\?\s*int\(std::min\((\d+)LL,"
            r" std::max\(1LL, limit\)\)\) : 3;", text)
        self.assertIsNotNone(concurrent)
        self.assertLessEqual(int(concurrent.group(1)), 16)
        self.assertIn("int(std::min(32LL, std::max(1LL, threads))) : 8", text)

    def test_schedule_gate_checks_enabled_manual_and_running(self):
        gate = source()
        marker = "if (!info.enabled || info.manual_stopped || !info.running ||"
        self.assertIn(marker, gate)
        self.assertIn("!schedule_active(info, epoch_seconds())", gate)


class BoundedSettingsTests(unittest.TestCase):
    def test_temp_folder_is_validated_at_startup_and_on_apply(self):
        text = source()
        load = text.find('app.temp_dir = native.setting("temp_dir");')
        check = text.find("GetFileAttributesW(app.temp_dir.c_str())", load)
        clear = text.find("app.temp_dir.clear();", check)
        self.assertGreaterEqual(load, 0)
        self.assertGreater(check, load)
        self.assertGreater(clear, check)
        apply_at = text.find("app->temp_dir = wide(n.temp_dir);")
        apply_check = text.find("GetFileAttributesW(app->temp_dir.c_str())",
                                apply_at)
        apply_clear = text.find("app->temp_dir.clear();", apply_check)
        self.assertGreaterEqual(apply_at, 0)
        self.assertGreater(apply_check, apply_at)
        self.assertGreater(apply_clear, apply_check)

    def test_download_engine_falls_back_when_temp_folder_is_empty(self):
        self.assertIn("app->temp_dir.empty() ? dest_folder : app->temp_dir",
                      source())

    def test_server_file_date_round_trips_in_options(self):
        text = source()
        self.assertIn(
            'input.server_file_date = store.setting("server_file_date") == L"1";',
            text)
        self.assertIn(
            'set_text("server_file_date", v.server_file_date ? "1" : "0");', text)


@unittest.skipUnless(os.name == "nt" and EXE.is_file(),
                     "set MYDM_NATIVE_TEST_EXE to an isolated build")
class IsolatedNativeHostTests(unittest.TestCase):
    """Executable-backed checks against an isolated native host.

    Mirrors tests/test_native_job_origin.py: every APPDATA/LOCALAPPDATA/
    USERPROFILE path is redirected into a temporary directory, so neither the
    installed Beta nor its profile/database is read or written.
    """

    def setUp(self):
        isolated = pathlib.Path(tempfile.gettempdir()) / "opencode"
        self.temp = tempfile.TemporaryDirectory(
            prefix="mydm-engine-host-",
            dir=isolated if isolated.is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.env = os.environ.copy()
        for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            folder = self.root / key
            folder.mkdir()
            self.env[key] = str(folder)
        # Never inherit the loopback test hook from the caller's shell.
        self.env.pop("MYDM_NATIVE_ALLOW_PRIVATE_HOSTS", None)
        self.db = (self.root / "LOCALAPPDATA" / "MyDM" /
                   "native-preview.sqlite3")
        self.db.parent.mkdir()
        # `ping` never opens the store, so initialize the isolated schema
        # before a test seeds native_settings or reads native_jobs directly.
        self.host([{"id": 0, "action": "sync"}])

    def host(self, messages):
        frames = b"".join(
            struct.pack("<I", len(body)) + body
            for body in (json.dumps(message).encode() for message in messages))
        result = subprocess.run(
            [str(EXE), "--native-host"], input=frames,
            env=self.env, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        answers = []
        raw = result.stdout
        while raw:
            self.assertGreaterEqual(len(raw), 4)
            (length,) = struct.unpack("<I", raw[:4])
            answers.append(json.loads(raw[4:4 + length]))
            raw = raw[4 + length:]
        self.assertEqual(len(answers), len(messages))
        return answers

    def settings(self, **values):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.executemany(
                "INSERT OR REPLACE INTO native_settings(key,value) "
                "VALUES(?,?)", list(values.items()))
            connection.commit()

    def clear_setting(self, key):
        with closing(sqlite3.connect(self.db)) as connection:
            connection.execute("DELETE FROM native_settings WHERE key=?",
                               (key,))
            connection.commit()

    def jobs(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(
                "SELECT capture_id,status,size,threads,prompt_kind "
                "FROM native_jobs ORDER BY id").fetchall()

    def test_sync_enabled_is_independent_of_file_info(self):
        self.host([{"id": 1, "action": "ping"}])
        self.settings(show_file_info="0")
        sync, = self.host([{"id": 2, "action": "sync"}])
        self.assertTrue(sync["enabled"], sync)
        self.settings(capture_enabled="0")
        sync, = self.host([{"id": 3, "action": "sync"}])
        self.assertFalse(sync["enabled"], sync)
        # Public-only policy payload: token arrays, never local paths or
        # credentials.
        self.assertIsInstance(sync["blocked_sites"], list)
        self.assertIsInstance(sync["allowed_extensions"], list)
        for private in ("download_dir", "cookies", "proxy_url", "temp_dir"):
            self.assertNotIn(private, sync)

    def test_capture_size_threads_and_idempotency(self):
        self.host([{"id": 1, "action": "ping"}])
        self.settings(threads="5")
        first, second, file_info = self.host([
            {"id": 2, "action": "enqueue", "captureId": "engine-size-id",
             "url": "https://example.test/engine.bin",
             "filename": "engine.bin", "fileSize": 4242},
            {"id": 3, "action": "enqueue", "captureId": "engine-size-id",
             "url": "https://example.test/engine.bin",
             "filename": "engine.bin", "fileSize": 4242},
            {"id": 4, "action": "fileInfo",
             "url": "https://example.test/file-info.bin",
             "filename": "file-info.bin", "fileSize": 777},
        ])
        self.assertTrue(first["ok"] and second["ok"] and file_info["ok"],
                        (first, second, file_info))
        # Default settings prompt: both enqueue and fileInfo persist an
        # awaiting placeholder and acknowledge it as persisted, while the
        # duplicate captureId resolves to the same job.
        for answer in (first, second, file_info):
            self.assertTrue(answer["accepted_for_display"], answer)
            self.assertTrue(answer["download_persisted"], answer)
            self.assertTrue(answer["prompt_required"], answer)
        self.assertEqual(first["taskId"], second["taskId"])
        self.assertTrue(file_info["prompt_required"], file_info)
        self.assertEqual(self.jobs(), [
            ("engine-size-id", "awaiting", 4242, 5, "file_info"),
            ("", "awaiting", 777, 5, "file_info"),
        ])
        # Without a saved setting the engine default (8) applies and the
        # default-on prompt still awaits the user.
        self.clear_setting("threads")
        default, = self.host([
            {"id": 5, "action": "enqueue",
             "captureId": "engine-default-threads",
             "url": "https://example.test/default.bin",
             "filename": "default.bin"},
        ])
        self.assertTrue(default["ok"], default)
        self.assertTrue(default["prompt_required"], default)
        self.assertEqual(self.jobs()[-1],
                         ("engine-default-threads", "awaiting", 0, 8,
                          "file_info"))
        # Explicit show_file_info=0 keeps the silent bypass: queued row and
        # accepted_for_display=false without a prompt marker.
        self.settings(show_file_info="0")
        bypass, = self.host([
            {"id": 6, "action": "enqueue",
             "captureId": "engine-bypass-threads",
             "url": "https://example.test/bypass.bin",
             "filename": "bypass.bin", "fileSize": 99},
        ])
        self.assertTrue(bypass["ok"], bypass)
        self.assertFalse(bypass["accepted_for_display"], bypass)
        self.assertTrue(bypass["download_persisted"], bypass)
        self.assertNotIn("prompt_required", bypass)
        self.assertTrue(bypass["taskId"])
        self.assertEqual(self.jobs()[-1],
                         ("engine-bypass-threads", "queued", 99, 8, ""))


if __name__ == "__main__":
    unittest.main()
