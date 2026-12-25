"""Redownload is a fresh start of the SAME job, with the normal refresh path.

Redownload must not remove/re-add the job under a numbered name: it discards
the old checkpoints and partial, keeps the job identity, and then behaves like
any explicit start -- an expired link is refreshed, and if that is not
possible the user is asked to refresh the address in the browser.
"""

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAIN = ROOT / "native" / "main.cpp"


class RedownloadSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MAIN.read_text(encoding="utf-8", errors="replace")

    def slice(self, start, end):
        begin = self.text.index(start)
        return self.text[begin:self.text.index(end, begin)]

    def test_redownload_restarts_the_same_job(self):
        body = self.slice("if (LOWORD(wparam) == ID_REDOWLOAD)",
                          "if (LOWORD(wparam) == ID_REFRESH_ADDRESS)")
        # Same row: no remove/add pair that orphaned the old partial and
        # renamed the download.
        self.assertNotIn("native.remove(", body)
        self.assertNotIn("native.add(", body)
        self.assertNotIn("unique_output(", body)
        self.assertIn("restart_from_scratch(row.id)", body)
        # From scratch: old partial and target are dealt with first.
        self.assertIn("s8_operable_partial(app, native, row)", body)
        self.assertIn("DeleteFileW(partial.c_str())", body)
        self.assertIn("L\".redownload-old\"", body)
        self.assertIn("MOVEFILE_REPLACE_EXISTING", body)
        # A stale refresh wait is abandoned and the old signed hint dropped.
        self.assertIn("stop_refresh_wait(app, false)", body)
        self.assertIn("clear_signed_hint(native, row.id)", body)
        # Same manual start/refresh contract as Resume: ignores queue/global
        # limits and does not occupy a queue slot.
        self.assertIn("resumed_for_error.insert(row.id)", body)
        self.assertIn("request_start(row.id)", body)
        self.assertIn("manual_start_job(app, row.id)", body)
        self.assertNotIn("advance_queue(app)", body)

    def test_restart_transaction_discards_identity_and_checkpoints(self):
        restart = self.slice("bool restart_from_scratch(",
                             "// User approved re-downloading from byte zero")
        for expected in ("BEGIN IMMEDIATE", "ROLLBACK", "COMMIT",
                         "status='queued'", "done=0", "validator=''",
                         "error_message=''", "error_code=''",
                         "retry_count=0", "partial_path=''",
                         "DELETE FROM native_segments WHERE job_id=?",
                         "status!='downloading'"):
            self.assertIn(expected, restart)
        # The known size/filename stay as identity for refresh matching.
        self.assertNotIn("size=0", restart)
        self.assertNotIn("filename=''", restart)

    def test_resume_failure_without_source_still_offers_browser_refresh(self):
        body = self.slice(
            "// One-time terminal-error presentation, matching Python",
            "// S10b: drag-out of completed download files")
        # The resumed branch delegates the whole prompt (including the
        # missing-page ask) to the shared Refresh Address command.
        self.assertIn("if (resumed)", body)
        self.assertIn("refresh_wait_busy(app, app->window)", body)
        self.assertIn("request_refresh_address(app, app->window, row, true)",
                      body)
        self.assertNotIn("MB_YESNO", body)
        # The plain error box is only the non-resumed branch.
        self.assertIn("MB_ICONERROR", body)

    def test_wait_owns_the_job_before_the_silent_scan(self):
        run = self.slice("void run_download(", "void download(App* app")
        self.assertIn("refresh_wait_owns_task(app, id)", run)
        self.assertIn("refresh_expired_link(app, row, db, stop, &refreshed_url)",
                      run)
        owns = self.slice("bool refresh_wait_owns_task(",
                          "bool refresh_expired_link(")
        self.assertIn("app->refresh_wait.active", owns)
        self.assertIn("app->refresh_wait.task_id == id", owns)


if __name__ == "__main__":
    unittest.main()
