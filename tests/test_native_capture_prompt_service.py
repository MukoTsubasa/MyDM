"""Compile-only tests for native/capture_prompt_service.h.

Covers the File Info prompt service preparation that main.cpp will wire
later (persisted schema/settings models + pipe-thread -> UI-thread posting
protocol). No windows are opened, no database is touched and main.cpp is
not linked: the harness exercises the pure state machine, the thread-safe
queue (including a multi-producer/multi-consumer scenario) and the
sanitized request facts built from ui_parity decisions. Python references:
App.show_file_info / FileInfoDialog (app/main.py:2884-2936, 332-515),
settings defaults (app/config_store.py:31-42, app/main.py:132-137) and the
/file-info IPC ack shape (app/ipc.py:321-341).
"""

import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
HARNESS = r"""
#include "capture_prompt_service.h"
#include <atomic>
#include <cassert>
#include <iostream>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

using namespace capture_prompt_service;

ui_parity::CapturePromptDecision prompt_decision(bool queue_panel = false) {
    ui_parity::CaptureForPrompt c;
    c.url = "https://cdn.example.org/v.mp4";
    c.filename = "My Video?.mp4";
    c.source_url = "https://page.example/watch";
    c.referer = "https://page.example/watch";
    c.category = "General";
    c.queue = "Fast";
    c.request_headers = {{"Cookie", "session=secret"},
                         {"User-Agent", "BrowserUA"}};
    c.has_dedicated_cookies = true;
    ui_parity::CapturePromptSettings s;
    s.download_dir = "C:\\DL";
    s.show_queue_panel = queue_panel;
    auto d = ui_parity::decide_capture_prompt(
        c, s, ui_parity::CaptureChannel::file_info, "C:\\DL", "Music");
    assert(d.prompt_required());
    return d;
}

PromptRequest request_for(std::int64_t job_id, bool queue_panel = false) {
    auto req = make_prompt_request(job_id, prompt_decision(queue_panel),
                                   {"General", "Video", "Music"},
                                   {"Default", "Fast"}, nullptr, "cap-1");
    assert(req);
    return *req;
}

void migrations() {
    auto& migrations = column_migrations();
    assert(migrations.size() == 4);
    std::vector<std::string> columns;
    for (const auto& m : migrations) {
        columns.push_back(std::string(m.table) + "." + m.column);
        assert(std::string(m.alter_sql).find("ALTER TABLE native_jobs ADD COLUMN ") == 0);
        assert(std::string(m.probe_sql) ==
               "SELECT " + std::string(m.column) + " FROM native_jobs LIMIT 0");
    }
    assert((columns == std::vector<std::string>{
        "native_jobs.description", "native_jobs.source_url",
        "native_jobs.category", "native_jobs.created_at"}));
    assert(std::string(migrations[0].alter_sql).find("description TEXT NOT NULL DEFAULT ''") != std::string::npos);
    assert(std::string(migrations[1].alter_sql).find("source_url TEXT NOT NULL DEFAULT ''") != std::string::npos);
    assert(std::string(migrations[2].alter_sql).find("category TEXT NOT NULL DEFAULT 'General'") != std::string::npos);
    assert(std::string(migrations[3].alter_sql).find("created_at INTEGER NOT NULL DEFAULT 0") != std::string::npos);
    // Idempotent by construction: probes gate every ALTER in the Store ctor,
    // and the backfill is the ALTER defaults themselves -- no invented times.
    assert(backfill_statements().empty());
    auto notes = backfill_notes();
    assert(notes.size() == 4);
    assert(notes[3].find("0 meaning unknown") != std::string::npos);
    assert(notes[3].find("(unknown)") != std::string::npos);
    assert(!created_at_known(0) && !created_at_known(-5));
    assert(created_at_known(1735689600));
    assert(date_display_for_created_at(0, "2025-01-01") == "(unknown)");
    assert(date_display_for_created_at(1735689600, "2025-01-01") == "2025-01-01");
    // Legacy-row defaults after sanitize mirror the ALTER defaults.
    JobInfoFields legacy = sanitize_job_info_fields(JobInfoFields{"", "", "", -9});
    assert(legacy.category == "General" && legacy.created_at == 0);
    JobInfoFields info = sanitize_job_info_fields(
        {"  desc  ", "https://page.example/", "  ", 1735689600});
    assert(info.category == "General" && info.created_at == 1735689600);
}

void settings_roundtrip() {
    // Python defaults (config_store.py:31-42): true / false.
    CapturePromptSettingsModel defaults;
    assert(defaults.show_file_info && !defaults.show_queue_panel &&
           defaults.remember_category && defaults.category_paths.empty());
    assert(default_show_file_info() && !default_show_queue_panel() &&
           default_remember_category());

    CapturePromptSettingsModel model;
    model.show_file_info = false;
    model.show_queue_panel = true;
    model.category_paths = {{"Video", "D:\\My Videos"}, {"Music", "C:\\Music"}};
    std::vector<SettingsIssue> issues;
    auto encoded = encode_settings(model, &issues);
    assert(issues.empty());
    assert(encoded[kShowFileInfoKey] == "0");
    assert(encoded[kShowQueuePanelKey] == "1");
    assert(encoded[kRememberCategoryKey] == "1");
    assert(encoded[kCategoryPathsKey] ==
           "{\"Music\":\"C:\\\\Music\",\"Video\":\"D:\\\\My Videos\"}");
    CapturePromptSettingsModel decoded = decode_settings(encoded, &issues);
    assert(issues.empty());
    assert(!decoded.show_file_info && decoded.show_queue_panel &&
           decoded.remember_category);
    assert(decoded.category_paths == model.category_paths);

    // The exact JSON-object shape Python writes (app/main.py:2935).
    std::map<std::string, std::string> expected_paths{{"Video", "D:\\Movies"}};
    assert(decode_category_paths("{\"Video\":\"D:\\\\Movies\"}") == expected_paths);

    // Missing keys -> defaults, no issues.
    std::vector<SettingsIssue> none;
    CapturePromptSettingsModel empty = decode_settings({}, &none);
    assert(empty.show_file_info && !empty.show_queue_panel &&
           empty.remember_category && none.empty());

    // Remember write is unconditional; the master flag gates only reads
    // (app/main.py:423-426 vs 2935).
    CapturePromptSettingsModel remembered;
    assert(store_remembered_path(remembered, " Music ", " E:\\Tunes "));
    assert(remembered.category_paths["Music"] == "E:\\Tunes");
    assert(remembered_folder_for(remembered, "Music") == "E:\\Tunes");
    remembered.remember_category = false;
    assert(!remembered_folder_for(remembered, "Music"));
    assert(!store_remembered_path(remembered, "", "E:\\Tunes"));
    assert(!store_remembered_path(remembered, "Music", ""));

    // Bridge to the decision model's settings.
    auto ui_settings = to_ui_parity_settings(model, "C:\\DL");
    assert(!ui_settings.show_file_info && ui_settings.show_queue_panel &&
           ui_settings.download_dir == "C:\\DL");
}

void settings_validation() {
    std::vector<SettingsIssue> issues;
    auto model = decode_settings(
        {{kShowFileInfoKey, "maybe"}, {kCategoryPathsKey, "{not json"}}, &issues);
    assert(model.show_file_info);  // Python default substituted
    assert(model.category_paths.empty());
    assert(has_settings_issue(issues, SettingsIssueCode::invalid_bool));
    assert(has_settings_issue(issues,
                              SettingsIssueCode::invalid_category_paths_json));
    for (const auto& issue : issues)
        if (issue.code == SettingsIssueCode::invalid_category_paths_json)
            assert(issue.is_error);

    issues.clear();
    assert(decode_category_paths("[\"Video\"]", &issues).empty());
    assert(has_settings_issue(issues,
                              SettingsIssueCode::category_paths_not_object));

    issues.clear();
    auto paths = decode_category_paths(
        "{\"Video\":123,\"Music\":\"\",\"\":\"C:\\\\x\",\"Good\":\"C:\\\\Good\"}",
        &issues);
    std::map<std::string, std::string> expected{{"Good", "C:\\Good"}};
    assert(paths == expected);
    assert(has_settings_issue(issues,
                              SettingsIssueCode::category_path_entry_dropped));

    // Bool spellings encode writes, plus hand-edited variants.
    std::vector<SettingsIssue> clean;
    assert(decode_bool_setting("true", false, "f", &clean));
    assert(!decode_bool_setting("off", true, "f", &clean));
    assert(clean.empty());
    assert(encode_bool_setting(true) == "1" && encode_bool_setting(false) == "0");
}

void queue_fifo() {
    PromptRequestQueue queue;
    assert(!queue.drain_one());
    assert(queue.post(request_for(30), 100) == 1);
    assert(queue.post(request_for(10), 100) == 2);
    assert(queue.post(request_for(20), 100) == 3);
    // A second live request for the same placeholder is rejected.
    assert(queue.post(request_for(10), 100) == 0);
    assert(queue.pending_count() == 3 && queue.outstanding_count() == 3);
    assert(queue.contains(10) && !queue.contains(99));
    assert(queue.peek_pending()->placeholder_job_id == 30);

    // Invalid producer inputs never enter the queue.
    assert(!make_prompt_request(0, prompt_decision()));
    ui_parity::CaptureForPrompt c;
    c.url = "https://cdn.example.org/v.mp4";
    c.filename = "v.mp4";
    ui_parity::CapturePromptSettings off;
    off.show_file_info = false;  // Python bypass: auto-start, no prompt
    off.download_dir = "C:\\DL";
    auto bypass = ui_parity::decide_capture_prompt(
        c, off, ui_parity::CaptureChannel::file_info, "C:\\DL", "General");
    assert(bypass.auto_accepted());
    assert(!make_prompt_request(7, bypass));
    PromptRequest bogus;
    bogus.placeholder_job_id = 7;
    bogus.decision = bypass;
    assert(queue.post(bogus, 100) == 0);

    // FIFO drain order is post order, claimed into in-flight as presented.
    auto first = queue.drain_one();
    assert(first && first->placeholder_job_id == 30 && first->sequence == 1);
    assert(first->state == PromptLifecycle::presented);
    assert(queue.pending_count() == 2 && queue.in_flight_count() == 1);
    auto rest = queue.drain_all();
    assert(rest.size() == 2);
    assert(rest[0].placeholder_job_id == 10 && rest[1].placeholder_job_id == 20);
    assert(rest[0].sequence == 2 && rest[1].sequence == 3);
    assert(queue.abandon_all().size() == 3);
    assert(queue.outstanding_count() == 0);
}

void lifecycle_pure() {
    using L = PromptLifecycle;
    using E = PromptEvent;
    assert(next_prompt_state(L::pending_prompt, E::present) == L::presented);
    assert(next_prompt_state(L::pending_prompt, E::start) == L::accepted_start);
    assert(next_prompt_state(L::pending_prompt, E::later) == L::accepted_later);
    assert(next_prompt_state(L::pending_prompt, E::cancel) == L::cancelled);
    assert(next_prompt_state(L::pending_prompt, E::abandon) == L::abandoned);
    assert(next_prompt_state(L::presented, E::start) == L::accepted_start);
    assert(next_prompt_state(L::presented, E::later) == L::accepted_later);
    assert(next_prompt_state(L::presented, E::cancel) == L::cancelled);
    assert(next_prompt_state(L::presented, E::abandon) == L::abandoned);
    assert(!next_prompt_state(L::presented, E::present));
    for (L terminal : {L::accepted_start, L::accepted_later, L::cancelled,
                       L::abandoned}) {
        assert(prompt_state_is_terminal(terminal));
        assert(!next_prompt_state(terminal, E::start));
        assert(!next_prompt_state(terminal, E::abandon));
    }
    // Abandon and later keep the placeholder paused; only cancel removes it
    // and only start queues it.
    assert(placeholder_must_stay_paused(L::pending_prompt));
    assert(placeholder_must_stay_paused(L::presented));
    assert(placeholder_must_stay_paused(L::accepted_later));
    assert(placeholder_must_stay_paused(L::abandoned));
    assert(!placeholder_must_stay_paused(L::accepted_start));
    assert(!placeholder_must_stay_paused(L::cancelled));
    assert(placeholder_action_for(L::pending_prompt) == PlaceholderAction::none);
    assert(placeholder_action_for(L::accepted_start) ==
           PlaceholderAction::queue_and_start);
    assert(placeholder_action_for(L::accepted_later) ==
           PlaceholderAction::keep_paused_store_fields);
    assert(placeholder_action_for(L::cancelled) ==
           PlaceholderAction::delete_placeholder);
    assert(placeholder_should_be_removed(L::cancelled));
    assert(placeholder_action_for(L::abandoned) ==
           PlaceholderAction::keep_paused_abandoned);
    assert(kWmAppOffsetCapturePrompt == 26);
}

void complete_start_later_cancel() {
    PromptRequestQueue queue;
    assert(queue.post(request_for(1, true), 100) == 1);
    assert(queue.post(request_for(2, true), 100) == 2);
    assert(queue.post(request_for(3, true), 100) == 3);
    auto drained = queue.drain_all();
    assert(drained.size() == 3);

    std::vector<std::int64_t> started, latered, cancelled;
    std::vector<std::pair<std::string, std::string>> remembered;
    PromptOutcomeCallbacks callbacks;
    callbacks.on_start = [&](std::int64_t id,
                             const ui_parity::CaptureAcceptance& a) {
        assert(a.start_now && a.proceed);
        started.push_back(id);
        return true;
    };
    callbacks.on_later = [&](std::int64_t id,
                             const ui_parity::CaptureAcceptance& a) {
        assert(a.paused && !a.start_now && a.proceed);
        latered.push_back(id);
        return true;
    };
    callbacks.on_cancel = [&](std::int64_t id) {
        cancelled.push_back(id);
        return true;
    };
    callbacks.on_remember_category_path =
        [&](const std::string& category, const std::string& dest_dir) {
            remembered.push_back({category, dest_dir});
            return true;
        };

    // Start with edits + remember (app/main.py:2929 resume + 2934 save).
    ui_parity::PromptFields edited = drained[0].fields();
    edited.filename = "Renamed.mp4";
    edited.dest_path = "D:\\Movies\\Renamed.mp4";
    edited.category = "Video";
    edited.description = "  trimmed  ";
    auto started_result = queue.complete(
        1, ui_parity::CapturePromptChoice::start, edited, true);
    assert(started_result);
    assert(started_result->state == PromptLifecycle::accepted_start);
    assert(started_result->outcome == PromptOutcome::start);
    assert(started_result->acceptance.final_filename == "Renamed.mp4");
    assert(started_result->acceptance.dest_dir == "D:\\Movies");
    assert(started_result->acceptance.category == "Video");
    assert(started_result->acceptance.description == "trimmed");
    assert(started_result->remember_category_path);
    AppliedOutcome applied_start = apply_prompt_outcome(*started_result, callbacks);
    assert(applied_start.callback_invoked && applied_start.callback_ok);
    assert(applied_start.remember_invoked && applied_start.remember_ok);
    assert((started == std::vector<std::int64_t>{1}));
    assert(remembered.size() == 1 && remembered[0].first == "Video" &&
           remembered[0].second == "D:\\Movies");
    // Double-answer is rejected, never re-applied.
    assert(!queue.complete(1, ui_parity::CapturePromptChoice::start, edited));
    assert(!queue.abandon(1));

    // Later: placeholder stays paused, edited description is stored.
    ui_parity::PromptFields later_edited = drained[1].fields();
    later_edited.description = "watch later";
    auto later_result = queue.complete(
        2, ui_parity::CapturePromptChoice::later, later_edited, false);
    assert(later_result && later_result->state == PromptLifecycle::accepted_later);
    assert(later_result->acceptance.description == "watch later");
    AppliedOutcome applied_later = apply_prompt_outcome(*later_result, callbacks);
    assert(applied_later.callback_invoked && applied_later.callback_ok);
    assert(!applied_later.remember_invoked);
    assert((latered == std::vector<std::int64_t>{2}));

    // Cancel: placeholder row is removed via callback; nothing proceeds.
    auto cancel_result = queue.complete(
        3, ui_parity::CapturePromptChoice::cancel, drained[2].fields(), true);
    assert(cancel_result && cancel_result->state == PromptLifecycle::cancelled);
    assert(!cancel_result->acceptance.proceed);
    assert(!cancel_result->remember_category_path);
    AppliedOutcome applied_cancel =
        apply_prompt_outcome(*cancel_result, callbacks);
    assert(applied_cancel.callback_invoked && applied_cancel.callback_ok);
    assert((cancelled == std::vector<std::int64_t>{3}));
    assert(remembered.size() == 1);  // cancel never remembers

    // Unbound callbacks report not-applied instead of pretending success.
    AppliedOutcome unbound = apply_prompt_outcome(*started_result,
                                                  PromptOutcomeCallbacks{});
    assert(!unbound.callback_invoked && !unbound.callback_ok);
    assert(queue.outstanding_count() == 0);
    // A completed placeholder frees its job id for a fresh request.
    assert(queue.post(request_for(1), 200) == 4);
    assert(queue.abandon_all().size() == 1);
}

void abandon_timeout() {
    PromptRequestQueue queue;
    assert(queue.post(request_for(11), 100) == 1);  // never claimed
    assert(queue.post(request_for(12), 100) == 2);  // claimed below
    auto claimed = queue.drain_one();
    assert(claimed && claimed->placeholder_job_id == 11);
    auto claimed2 = queue.drain_one();
    assert(claimed2 && claimed2->placeholder_job_id == 12);

    assert(queue.abandon_timed_out(159, 60).empty());
    assert(queue.abandon_timed_out(160, 60).size() == 2);
    assert(queue.outstanding_count() == 0);
    // Rebuild to inspect the abandoned results themselves.
    PromptRequestQueue queue2;
    assert(queue2.post(request_for(21), 100) == 1);
    assert(queue2.post(request_for(22), 130) == 2);
    auto results = queue2.abandon_timed_out(160, 60);
    assert(results.size() == 1 && results[0].placeholder_job_id == 21);
    assert(results[0].outcome == PromptOutcome::abandon);
    assert(results[0].state == PromptLifecycle::abandoned);
    assert(results[0].acceptance.paused && results[0].acceptance.proceed);
    assert(!results[0].remember_category_path);
    assert(placeholder_action_for(results[0].state) ==
           PlaceholderAction::keep_paused_abandoned);
    AppliedOutcome applied = apply_prompt_outcome(results[0], PromptOutcomeCallbacks{});
    assert(!applied.callback_invoked);  // abandon touches no Store row
    assert(queue2.outstanding_count() == 1);
    assert(queue2.abandon_timed_out(9999, 0).empty());  // timeout<=0 disables
    auto rest = queue2.abandon_all();
    assert(rest.size() == 1 && rest[0].placeholder_job_id == 22);
}

void probe_slot_scenario() {
    auto slot = std::make_shared<ProbeResultSlot>();
    auto req = make_prompt_request(41, prompt_decision(), {}, {}, slot);
    assert(req);
    // Producer-owned worker (never the posting thread) fills the slot.
    ui_parity::PromptFields probe_fields = req->fields();
    assert(probe_fields.probe_size_on_prompt);
    std::thread worker([slot, probe_fields] {
        run_probe_callback(
            [](const ui_parity::PromptFields& fields) {
                assert(fields.probe_size_on_prompt);
                return ProbeFacts{true, true, 2048, "2.00 KB"};
            },
            probe_fields, slot);
    });
    worker.join();
    assert(slot->ready());
    assert(slot->get().completed && slot->get().size_bytes == 2048);
    PromptRequestQueue queue;
    assert(queue.post(*req, 100) == 1);
    auto drained = queue.drain_one();
    assert(drained);
    assert(drained->fields().size_known);
    assert(drained->fields().supplied_file_size == 2048);
}

void credentials_not_representable() {
    auto decision = prompt_decision();
    // Hand-stuff credential-shaped headers into the field set; the factory
    // must strip every one of them (ui_parity allowlist + bool-only cookies).
    decision.fields.safe_headers["cookie"] = "session=secret";
    decision.fields.safe_headers["authorization"] = "Bearer secret";
    decision.fields.safe_headers["proxy-authorization"] = "Basic secret";
    auto req = make_prompt_request(51, decision);
    assert(req);
    assert(req->fields().safe_headers.size() == 1);
    assert(req->fields().safe_headers.count("user-agent") == 1);
    assert(req->fields().has_dedicated_cookies);  // boolean survives, value does not
    for (const auto& entry : req->fields().safe_headers)
        assert(entry.second.find("secret") == std::string::npos);
    auto result = decision_result_for(
        *req, ui_parity::CapturePromptChoice::start, req->fields());
    assert(result.acceptance.headers_to_replay.count("cookie") == 0);
    assert(result.acceptance.headers_to_replay.count("authorization") == 0);
    assert(result.acceptance.has_dedicated_cookies);
    for (const auto& entry : result.acceptance.headers_to_replay)
        assert(entry.second.find("secret") == std::string::npos);
}

void multithreaded_queue() {
    PromptRequestQueue queue;
    constexpr int kProducers = 4;
    constexpr int kPerProducer = 25;
    constexpr std::int64_t kTotal = kProducers * kPerProducer;
    std::atomic<bool> producers_done{false};
    std::mutex mutex;
    std::vector<std::uint64_t> sequences;
    std::set<std::int64_t> consumed_jobs;
    int completed = 0;

    std::vector<std::thread> consumers;
    for (int c = 0; c < 2; ++c) {
        consumers.emplace_back([&] {
            while (!producers_done.load() || queue.outstanding_count() > 0) {
                auto drained = queue.drain_one();
                if (!drained) {
                    std::this_thread::yield();
                    continue;
                }
                auto result = queue.complete(
                    drained->sequence, ui_parity::CapturePromptChoice::start,
                    drained->fields(), false);
                assert(result);
                std::lock_guard<std::mutex> lock(mutex);
                assert(consumed_jobs.insert(drained->placeholder_job_id).second);
                ++completed;
            }
        });
    }
    std::vector<std::thread> producers;
    for (int p = 0; p < kProducers; ++p) {
        producers.emplace_back([&, p] {
            for (int i = 0; i < kPerProducer; ++i) {
                std::int64_t job_id = p * kPerProducer + i + 1;
                auto req = make_prompt_request(job_id, prompt_decision());
                assert(req);
                std::uint64_t sequence = queue.post(*req, 1000);
                assert(sequence > 0);
                std::lock_guard<std::mutex> lock(mutex);
                sequences.push_back(sequence);
            }
        });
    }
    for (auto& producer : producers) producer.join();
    producers_done.store(true);
    for (auto& consumer : consumers) consumer.join();

    assert(completed == kTotal);
    assert(static_cast<std::int64_t>(consumed_jobs.size()) == kTotal);
    assert(*consumed_jobs.begin() == 1 && *consumed_jobs.rbegin() == kTotal);
    assert(static_cast<std::int64_t>(sequences.size()) == kTotal);
    std::set<std::uint64_t> unique(sequences.begin(), sequences.end());
    assert(static_cast<std::int64_t>(unique.size()) == kTotal);
    assert(*unique.begin() == 1 && *unique.rbegin() == kTotal);
    assert(queue.outstanding_count() == 0);
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    std::string name(argv[1]);
    if (name == "migrations") migrations();
    else if (name == "settings_roundtrip") settings_roundtrip();
    else if (name == "settings_validation") settings_validation();
    else if (name == "queue_fifo") queue_fifo();
    else if (name == "lifecycle_pure") lifecycle_pure();
    else if (name == "complete_start_later_cancel") complete_start_later_cancel();
    else if (name == "abandon_timeout") abandon_timeout();
    else if (name == "probe_slot") probe_slot_scenario();
    else if (name == "credentials") credentials_not_representable();
    else if (name == "multithread") multithreaded_queue();
    else return 2;
    std::cout << "ok\n";
}
"""


@unittest.skipUnless(shutil.which("zig"), "zig C++ compiler is required")
class NativeCapturePromptServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mydm-capture-prompt-")
        cls.addClassCleanup(cls.temp.cleanup)
        source = pathlib.Path(cls.temp.name) / "capture_prompt.cpp"
        cls.exe = pathlib.Path(cls.temp.name) / "capture_prompt.exe"
        source.write_text(HARNESS, encoding="utf-8")
        result = subprocess.run(
            ["zig", "c++", "-std=c++17", "-O0", "-Wall", "-Wextra", "-Werror",
             "-pthread", "-I", str(ROOT / "native"),
             str(source), "-o", str(cls.exe)],
            capture_output=True, text=True, timeout=180, check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def check(self, scenario):
        result = subprocess.run(
            [str(self.exe), scenario], capture_output=True,
            text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_schema_migrations_cover_all_columns_idempotently(self):
        self.check("migrations")

    def test_settings_defaults_and_encode_decode_roundtrip(self):
        self.check("settings_roundtrip")

    def test_settings_validation_issues(self):
        self.check("settings_validation")

    def test_queue_fifo_ordering_and_duplicate_rejection(self):
        self.check("queue_fifo")

    def test_pure_lifecycle_transitions(self):
        self.check("lifecycle_pure")

    def test_complete_start_later_cancel_and_callbacks(self):
        self.check("complete_start_later_cancel")

    def test_abandon_timeout_stays_paused(self):
        self.check("abandon_timeout")

    def test_probe_result_slot_fills_without_blocking_post(self):
        self.check("probe_slot")

    def test_credentials_not_representable_in_request_facts(self):
        self.check("credentials")

    def test_multi_producer_multi_consumer_queue(self):
        self.check("multithread")

    def test_header_structure_and_wm_app_choice(self):
        text = (ROOT / "native" / "capture_prompt_service.h").read_text(
            encoding="utf-8")
        low = text.lower()
        # Header-only/pure: no Win32 window creation, no SQLite, no network.
        for banned in ("#include <windows.h>", "createwindow", "sqlite3_",
                       "winhttp", "messageboxw("):
            self.assertNotIn(banned, low)
        # Credentials cannot be represented: sanitized allowlist + bool only.
        self.assertIn("sanitized_prompt_headers", text)
        self.assertIn("has_dedicated_cookies", text)
        for banned in ("std::string cookies", "cookie_header",
                       "std::string cookie"):
            self.assertNotIn(banned, low)
        # Documented persist-before-ack protocol.
        for needle in ("persist-before-ack", "pending_prompt", "presented",
                       "accepted_start", "accepted_later", "abandoned",
                       "never auto-started"):
            self.assertIn(needle, text)
        # WM_APP+26 is free in main.cpp today (+1,+2,+20,+21,+22,+25,+30,+31
        # in use, +32 refresh-wait done added later; +22 grabber status and
        # +30/+31 updater phases added in stage L -- +26 remains free).
        self.assertIn("kWmAppOffsetCapturePrompt = 26", text)
        main = (ROOT / "native" / "main.cpp").read_text(encoding="utf-8")
        used = {int(m) for m in re.findall(r"WM_APP\s*\+\s*(\d+)", main)}
        self.assertEqual(used, {1, 2, 20, 21, 22, 25, 30, 31, 32})
        self.assertNotIn(26, used)


if __name__ == "__main__":
    unittest.main()
